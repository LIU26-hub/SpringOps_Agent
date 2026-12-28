"""工具协议：所有外部能力统一实现这个抽象基类。

对应文档 8.2 的 AgentTool 定义和 14.4 的约定：
「工具统一实现 AgentTool 协议，定义 name、description、input_schema、execute 和可选 reconcile」。

为什么用 ABC 而不是"大家自觉遵守同一个函数签名"？
因为注册表是启动时构建的。某个工具少写一个 execute，ABC 会在**实例化那一刻**报错，
你在开发机上立刻知道；而鸭子类型会等到线上模型恰好选中这个工具时才炸，
而且报的是"TypeError: object is not callable"这种看不出根因的错。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.domain.enums import ErrorCode, ToolStatus


@dataclass
class ToolResult:
    """工具执行的统一返回结构（文档 8.2 / 11.3）。

    为什么不让 execute 直接返回原始数据？三个理由：
    1. 模型需要知道"这次是查不到数据"还是"查询失败"——语义完全不同，
       前者该换指标名，后者该重试。裸数据表达不了这件事。
    2. ExecutionManager 要记执行记录，需要统一的字段口径。
    3. safe_summary 存在的意义：日志内容、异常堆栈可能带 token、手机号。
       文档 12.3 要求进模型前先脱敏，这个字段就是脱敏发生的口子。
    """

    status: ToolStatus
    data: Any = None
    error_code: ErrorCode | None = None
    message: str | None = None
    safe_summary: str | None = None

    # 下面两个不由工具自己填，由 ExecutionManager 在执行后盖章。
    # 这是刻意的职责分离：工具不知道自己被记了哪条账，
    # 所以它也无法通过伪造 id 来让某条结论"看起来有证据"。
    execution_id: str | None = None
    evidence_id: str | None = None

    def as_tool_message(self) -> dict[str, Any]:
        """转成回填给模型的 role="tool" 消息体。

        只暴露模型需要的东西。注意没有把 Python 异常对象序列化出去 ——
        文档 14.4：「不把异常堆栈直接拼接给模型」。堆栈既烧 token，
        又可能泄露路径和内部结构，对模型判断根因还几乎没帮助。
        """
        return {
            "status": self.status.value,
            "data": self.data,
            "error_code": self.error_code.value if self.error_code else None,
            "message": self.message,
        }


class AgentTool(ABC):
    """一个工具 = 一个外部只读能力。

    铁律（文档 7.2 表格的 Tool 行）：
      工具负责「封装单一外部能力、输入输出规范化」；
      工具**不应该**负责「自行决定是否允许当前用户执行」。
    所以这里没有任何权限判断代码。权限在 PolicyEngine 里（app/harness/policy_engine.py）。
    """

    name: str = ""
    description: str = ""
    # JSON Schema 的 properties 部分，会被塞进模型的 tools[].function.parameters
    input_schema: dict[str, Any] = {}

    @abstractmethod
    async def execute(self, **kwargs: Any) -> ToolResult:
        """执行工具。实现者必须自己保证：设置超时、异常转成 ToolResult 而不是往上抛。

        为什么是 async：文档 9.8 要求"单任务内有限并发"。第 2 步你已经看到模型
        一次要了三个工具，同步实现就只能串行等三次网络往返。
        """

    async def reconcile(self, payload: dict[str, Any]) -> ToolStatus:
        """UNKNOWN 对账钩子（文档 9.6 / 10.4）。

        默认返回 UNKNOWN 而不是猜 SUCCEEDED —— 对账不确定时必须保守，
        宁可进人工处理，也不能重放可能的副作用。
        """
        return ToolStatus.UNKNOWN


METRIC_NAMES = (
    "error_rate",
    "p95_latency_ms",
    "pod_restart",
    "cpu_usage_percent",
    "memory_usage_percent",
    "db_pool_pending",
    "mq_backlog",
)


@dataclass
class MockMetricsTool(AgentTool):
    """第 3 步用的假数据源：把第 2 步的 fake_query_metrics 正式化。

    它同时是"为什么需要 ToolRegistry"的第一个证据 ——
    第 2 步里 schema 和实现分两处手写，很容易改不同步；
    这里 schema 由工具自己带着，注册表直接读，改一处即可。
    """

    dataset: dict[tuple[str, str], list[dict[str, Any]]] = field(default_factory=dict)

    name: str = "query_metrics"
    description: str = (
        "查询 Spring Boot 服务的运行指标。仅支持白名单指标："
        "error_rate（5xx 比例）、p95_latency_ms（P95 延迟）、pod_restart（实例重启次数）、"
        "cpu_usage_percent（CPU 使用率）、memory_usage_percent（内存使用率）、"
        "db_pool_pending（等待数据库连接的线程数）、mq_backlog（消息队列积压条数）。"
    )
    input_schema: dict[str, Any] = field(default_factory=lambda: {
        "type": "object",
        "properties": {
            "service": {"type": "string", "description": "服务名，如 order-service"},
            "metric": {"type": "string", "enum": list(METRIC_NAMES)},
            "window_minutes": {"type": "integer", "minimum": 1, "maximum": 60},
        },
        "required": ["service", "metric", "window_minutes"],
    })

    async def execute(self, **kwargs: Any) -> ToolResult:
        service = kwargs.get("service")
        metric = kwargs.get("metric")
        if not service or not metric:
            # 缺参数属于 ValidationError（文档 9.5）：拒绝并返回可修正的错误，不重试
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message="service 和 metric 均为必填",
            )
        series = self.dataset.get((service, metric))
        if series is None:
            # BusinessError：如实告知，让模型据此调整调查假设，而不是让它以为"一切正常"
            return ToolResult(
                status=ToolStatus.NO_DATA,
                message=(
                    f"没有 {service} 的 {metric} 指标数据"
                    "（可能该服务未采集此指标或指标名不在其白名单内），"
                    "请确认服务名后改用其他指标或缩小范围"
                ),
            )
        return ToolResult(
            status=ToolStatus.SUCCEEDED,
            data={"series": series},
            safe_summary=f"{service}.{metric} 返回 {len(series)} 个数据点",
        )
