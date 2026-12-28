"""ExecutionManager：一次工具调用从创建记录到结果回填的完整生命周期。

对应文档 9.2 的执行流水线：
  工具名白名单 -> 参数解析 -> 任务策略 -> 预算 -> 建执行记录 -> 限时执行
  -> 异常降级 -> 更新执行记录 -> 返回 ToolResult

为什么要在循环和工具之间再插一层 manager，而不是直接 tool.execute？
1. 每次调用都要留下一张账（执行记录）。模型说"我查过日志"时，能对出是哪一条、花多久、成没成。
2. 超时只能在这里拦。工具自己可能永远不返回，等它自己发现超时就晚了。
3. execution_id 由这里盖章（ToolResult.execution_id）—— 工具不知道自己被记了哪条账，
   也就无法伪造"我有一条证据"。
"""

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol

from app.domain.enums import RETRYABLE, ErrorCode, ExecutionStatus, ToolStatus
from app.harness.budget import ExecutionBudget
from app.harness.policy_engine import PolicyEngine
from app.harness.task_control import TaskControl
from app.harness.tool_registry import ToolRegistry
from app.tools.base import ToolResult

MAX_OUTPUT_CHARS = 4000


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class ExecutionRecord:
    """一次工具调用的事实记录（文档 10.3 字段的精简版，先放内存里）。"""

    execution_id: str
    tool_name: str
    arguments: str
    status: ExecutionStatus
    error_code: ErrorCode | None = None
    message: str | None = None
    started_at: datetime = field(default_factory=_now)
    finished_at: datetime | None = None
    duration_ms: int | None = None
    attempt: int = 1
    """这是第几次尝试（1 起步）。可重试错误会重跑，次数就是它。"""
    output_json: str | None = None
    """工具返回数据的 JSON 摘要；太大只留前 MAX_OUTPUT_CHARS 字（文档 10.2）。"""


class ExecutionStore(Protocol):
    """执行记录的落库口子。ExecutionManager 只认这两个方法，不关心背后是 MySQL 还是内存。"""

    def start_execution(self, task_id: str, record: ExecutionRecord) -> None: ...

    def finish_execution(self, task_id: str, record: ExecutionRecord) -> None: ...


class ExecutionManager:
    def __init__(self, registry: ToolRegistry, policy: PolicyEngine, budget: ExecutionBudget,
                 control: TaskControl | None = None,
                 store: ExecutionStore | None = None,
                 task_id: str | None = None) -> None:
        self._registry = registry
        self._policy = policy
        self._budget = budget
        self._control = control
        self._store = store
        self._task_id = task_id
        self._records: list[ExecutionRecord] = []

    @property
    def records(self) -> list[ExecutionRecord]:
        """按发生顺序返回所有执行记录的副本。"""
        return list(self._records)

    async def execute(self, tool_name: str, raw_arguments: str) -> ToolResult:
        record = ExecutionRecord(
            execution_id=f"exec_{len(self._records) + 1:04d}",
            tool_name=tool_name,
            arguments=raw_arguments,
            status=ExecutionStatus.RUNNING,
        )
        # 先记账再执行：执行途中进程崩了，账本上至少留着一条 RUNNING（文档 10.4 的对账起点）。
        self._records.append(record)
        if self._store is not None and self._task_id:
            self._store.start_execution(self._task_id, record)

        # ---- 0. 任务级控制：整单已超时或被取消，任何工具都不再执行（文档 9.7） ----
        stop = self._control.stop_reason() if self._control else None
        if stop:
            code = ErrorCode.TASK_CANCELLED if self._control.cancelled else ErrorCode.TASK_TIMEOUT
            return self._finish(record, ToolResult(
                status=ToolStatus.DENIED, error_code=code, message=stop,
            ))

        # ---- 1. 工具名白名单（注册表） ----
        tool = self._registry.lookup(tool_name)
        if tool is None:
            return self._finish(record, ToolResult(
                status=ToolStatus.DENIED,
                error_code=ErrorCode.TOOL_NOT_FOUND,
                message=f"工具 {tool_name} 未注册，请改用已注册的工具",
            ))

        # ---- 2. 参数解析 ----
        try:
            args = json.loads(raw_arguments)
        except json.JSONDecodeError:
            return self._finish(record, ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message="arguments 不是合法 JSON，请修正后重新调用",
            ))
        if not isinstance(args, dict):
            return self._finish(record, ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message='arguments 必须是 JSON 对象，例如 {"service": "order-service"}',
            ))

        # ---- 3. 任务策略 ----
        denial = self._policy.check(tool_name)
        if denial:
            return self._finish(record, ToolResult(
                status=ToolStatus.DENIED,
                error_code=ErrorCode.POLICY_DENIED,
                message=denial,
            ))

        # ---- 4. 预算 ----
        denial = self._budget.tool_denial(tool_name)
        if denial:
            return self._finish(record, ToolResult(
                status=ToolStatus.DENIED,
                error_code=ErrorCode.BUDGET_EXCEEDED,
                message=denial,
            ))

        # ---- 5. 限时执行（可重试错误才重试，退避逐次翻倍） ----
        timeout = self._policy.tool_timeout_seconds
        max_attempts = 1 + max(0, self._policy.max_retries)
        for attempt in range(1, max_attempts + 1):
            record.attempt = attempt
            result = await self._run_once(tool, args, tool_name, timeout)
            if result.error_code not in RETRYABLE or attempt == max_attempts:
                break
            if self._control and self._control.stop_reason():
                break
            await asyncio.sleep(self._policy.retry_base_delay_seconds * (2 ** (attempt - 1)))
            if self._control and self._control.stop_reason():
                break
        return self._finish(record, result)

    @staticmethod
    async def _run_once(tool, args: dict, tool_name: str, timeout: float) -> ToolResult:
        try:
            return await asyncio.wait_for(tool.execute(**args), timeout=timeout)
        except asyncio.TimeoutError:
            return ToolResult(
                status=ToolStatus.TIMEOUT,
                error_code=ErrorCode.TOOL_TIMEOUT,
                message=f"工具 {tool_name} 执行超过 {timeout} 秒，已终止；可缩小查询范围或换用其他工具",
            )
        except Exception as exc:            # noqa: BLE001
            # 工具内部炸了不能带崩整个任务：降级成一条消息回去，堆栈不进上下文（文档 14.4）。
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INTERNAL_ERROR,
                message=f"工具执行异常：{type(exc).__name__}",
            )

    def _finish(self, record: ExecutionRecord, result: ToolResult) -> ToolResult:
        result.execution_id = record.execution_id     # 盖章
        if record.attempt > 1 and result.message:
            result.message = f"{result.message}（已尝试 {record.attempt} 次）"
        record.status = ExecutionStatus(result.status.value)
        record.error_code = result.error_code
        record.message = result.message
        record.finished_at = _now()
        record.duration_ms = int((record.finished_at - record.started_at).total_seconds() * 1000)
        if result.data is not None:
            dumped = json.dumps(result.data, ensure_ascii=False, default=str)
            record.output_json = dumped[:MAX_OUTPUT_CHARS]
        if self._store is not None and self._task_id:
            self._store.finish_execution(self._task_id, record)
        return result
