"""日志查询工具（mock 版）。

第 3 周接 Loki 时只需要换 execute 里的取数方式，name / input_schema / 状态语义全部保留。

这个工具最重要的不是"取日志"，而是把三种"没拿到数据"分成了三种不同的话：
  1. 你没给 service            -> FAILED + INVALID_ARGUMENTS（你的请求本身不合法，修好再来）
  2. service 不在日志库白名单里  -> NO_DATA（这个方向不存在，换个服务或换工具）
  3. service 有日志但没有 ERROR  -> SUCCEEDED + 空 entries（这是一条**有效反证**，不是失败）

第 3 种最容易写错。如果把它也返回 NO_DATA，模型会以为"这个服务没接日志采集"，
从而放弃一条本可以排除掉整类根因的证据。
"""

from dataclasses import dataclass, field
from typing import Any
import re

from app.domain.enums import ErrorCode, ToolStatus
from app.tools.base import AgentTool, ToolResult

# 文档 12.3：查询结果进入模型前先做字段脱敏。
# 真实 Loki 返回的是原始行，里面可能有 token、内网邮箱、手机号。
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[email]"),
    (re.compile(r"(?i)(token|password|secret|authorization)\s*[=:]\s*\S+"), r"\1=[REDACTED]"),
    (re.compile(r"\b1[3-9]\d{9}\b"), "[phone]"),
)

MAX_LIMIT = 200
DEFAULT_LIMIT = 50


@dataclass
class MockLogTool(AgentTool):
    """键是 service 本身（不是一维以上）。

    这是和 MockMetricsTool 唯一的结构差异，也是刻意的：
    指标必须 (service, metric) 两个维度才定位到一条时间序列；
    日志按 service 归档，level 只是这一批日志上的过滤条件，不该参与"存不存在"的判定。
    """

    dataset: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    name: str = "query_logs"
    description: str = (
        "按服务查询应用日志，用于拿到具体异常类型和堆栈。"
        "与 query_metrics 的分工：指标只说明'哪个现象在恶化'，本工具说明'为什么恶化'。"
        "已知服务名但不知道异常类型时应调用本工具。level 省略时返回全部级别。"
    )
    input_schema: dict[str, Any] = field(default_factory=lambda: {
        "type": "object",
        "properties": {
            "service": {
                "type": "string",
                "description": "服务名，必须与部署名一致，如 order-service、seatflow-api",
            },
            "level": {"type": "string", "enum": ["ERROR", "WARN"]},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_LIMIT,
                "description": f"最多返回多少条，默认 {DEFAULT_LIMIT}，上限 {MAX_LIMIT}",
            },
        },
        "required": ["service"],
    })

    async def execute(self, **kwargs: Any) -> ToolResult:
        service = kwargs.get("service")
        level = kwargs.get("level")
        limit = kwargs.get("limit", DEFAULT_LIMIT)

        # ---- 校验必须排在查数据之前 ----
        # 一旦反过来，缺 service 时 dataset.get(None) 返回 None，
        # 工具就会回一句"该服务没有日志"——模型会把这句假话写进报告的 findings。
        if not isinstance(service, str) or not service.strip():
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message="service 为必填且不能为空字符串",
            )
        if level not in (None, "ERROR", "WARN"):
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message="level 只能是 ERROR 或 WARN，或省略",
            )
        # limit 越界时选择拒绝而不是 min(limit, 200) 夹小：
        # 夹小之后模型拿到 200 条，会以为自己看全了，进而对"错误种类是否收敛"下错结论。
        # 拒绝是可修正错误（文档 9.5），模型会改用更窄的过滤条件重查，那才是我们要的行为。
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message=f"limit 必须是 1 到 {MAX_LIMIT} 之间的整数，请缩小范围后重试",
            )

        entries = self.dataset.get(service)
        if entries is None:
            return ToolResult(
                status=ToolStatus.NO_DATA,
                message=(
                    f"日志库里没有 {service} 这个服务（可能未接入采集或名字不对），"
                    "请先确认服务名，或改用 query_metrics"
                ),
            )

        matched = [e for e in entries if level is None or e.get("level") == level]
        returned = matched[:limit]
        safe_entries = [
            {**e, "message": _redact(e.get("message", ""))}
            for e in returned
        ]
        return ToolResult(
            status=ToolStatus.SUCCEEDED,
            data={
                "entries": safe_entries,
                "total_matched": len(matched),
                "returned": len(returned),
                "truncated": len(matched) > len(returned),
            },
            safe_summary=(
                f"{service} level={level or 'ALL'} 命中 {len(matched)} 条，"
                f"返回前 {len(returned)} 条"
            ),
        )


def _redact(text: str) -> str:
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text
