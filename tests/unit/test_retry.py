"""重试分类与有界退避的离线测试（第 3 步第 1 小步）。

只对 RETRYABLE 表里的错误重试，最多 1 + max_retries 次，退避逐次翻倍；
不可重试错误（参数错、内部异常、UNKNOWN_OUTCOME 等）一次都不重试。
"""

import asyncio
import json

from app.domain.enums import ErrorCode, ExecutionStatus, ToolStatus
from app.harness.budget import ExecutionBudget
from app.harness.execution_manager import ExecutionManager
from app.harness.policy_engine import PolicyEngine
from app.harness.task_control import TaskControl
from app.harness.tool_registry import ToolRegistry
from app.tools.base import AgentTool, ToolResult


class FlakySlowTool(AgentTool):
    """前 slow_times 次故意超时，之后正常返回。"""

    name = "flaky"
    description = "前几次慢，之后正常"
    input_schema = {"type": "object", "properties": {}}

    def __init__(self, slow_times: int) -> None:
        self.slow_times = slow_times
        self.calls = 0

    async def execute(self, **kwargs):
        self.calls += 1
        if self.calls <= self.slow_times:
            await asyncio.sleep(1)
        return ToolResult(status=ToolStatus.SUCCEEDED, data={"ok": True})


class ErrorTool(AgentTool):
    """固定返回某个错误码的假工具，用来测分类。"""

    name = "err_tool"
    description = "返回指定错误"
    input_schema = {"type": "object", "properties": {}}

    def __init__(self, error_code: ErrorCode | None, status: ToolStatus = ToolStatus.FAILED) -> None:
        self.error_code = error_code
        self.status = status
        self.calls = 0

    async def execute(self, **kwargs):
        self.calls += 1
        return ToolResult(status=self.status, error_code=self.error_code, message="上游报错")


class CancelDuringTool(AgentTool):
    name = "cancel_tool"
    description = "执行时取消任务"
    input_schema = {"type": "object", "properties": {}}

    def __init__(self, control: TaskControl) -> None:
        self.control = control
        self.calls = 0

    async def execute(self, **kwargs):
        self.calls += 1
        self.control.cancel()
        await asyncio.sleep(1)
        return ToolResult(status=ToolStatus.SUCCEEDED)


def make_manager(tool, *, timeout: float = 0.02, max_retries: int = 2,
                 control: TaskControl | None = None, **extra) -> ExecutionManager:
    registry = ToolRegistry()
    registry.register(tool)
    return ExecutionManager(
        registry=registry,
        policy=PolicyEngine.of(tool.name, tool_timeout_seconds=timeout,
                               max_retries=max_retries, retry_base_delay_seconds=0.0),
        budget=ExecutionBudget(max_rounds=10, max_tool_calls=100, max_calls_per_tool=100,
                               max_total_tokens=10 ** 9),
        control=control, **extra,
    )


async def test_retryable_timeout_is_retried_until_it_succeeds():
    tool = FlakySlowTool(slow_times=2)
    mgr = make_manager(tool, max_retries=2)
    result = await mgr.execute("flaky", "{}")

    assert result.status is ToolStatus.SUCCEEDED
    assert tool.calls == 3                       # 1 次原调用 + 2 次重试
    record = mgr.records[0]
    assert record.attempt == 3
    assert record.status is ExecutionStatus.SUCCEEDED
    assert result.execution_id == "exec_0001"


async def test_retryable_error_stops_at_max_retries():
    tool = ErrorTool(ErrorCode.UPSTREAM_UNAVAILABLE)
    mgr = make_manager(tool, max_retries=2)
    result = await mgr.execute("err_tool", "{}")

    assert result.status is ToolStatus.FAILED
    assert result.error_code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert tool.calls == 3                       # 1 + max_retries
    assert "已尝试 3 次" in result.message
    assert mgr.records[0].attempt == 3


async def test_non_retryable_errors_are_never_retried():
    for code in (ErrorCode.INVALID_ARGUMENTS, ErrorCode.INTERNAL_ERROR,
                 ErrorCode.UNKNOWN_OUTCOME, ErrorCode.POLICY_DENIED):
        tool = ErrorTool(code)
        mgr = make_manager(tool, max_retries=2)
        await mgr.execute("err_tool", "{}")
        assert tool.calls == 1, f"{code} 不该被重试"
        assert mgr.records[0].attempt == 1


async def test_tool_raising_exception_is_not_retried():
    class Boom(AgentTool):
        name = "err_tool"
        description = "炸"
        input_schema = {"type": "object", "properties": {}}

        def __init__(self) -> None:
            self.calls = 0

        async def execute(self, **kwargs):
            self.calls += 1
            raise RuntimeError("boom")

    tool = Boom()
    mgr = make_manager(tool, max_retries=2)
    result = await mgr.execute("err_tool", "{}")

    assert result.error_code is ErrorCode.INTERNAL_ERROR
    assert tool.calls == 1
    assert mgr.records[0].attempt == 1


async def test_cancelled_task_is_not_retried_after_timeout():
    control = TaskControl()
    tool = CancelDuringTool(control)
    mgr = make_manager(tool, max_retries=2, control=control)
    result = await mgr.execute("cancel_tool", "{}")

    assert result.status is ToolStatus.TIMEOUT
    assert tool.calls == 1
    assert mgr.records[0].attempt == 1


async def test_retry_attempt_is_persisted_to_the_ledger():
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from app.persistence.db import Base, make_session_factory
    from app.persistence.repository import TaskRepository

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    repo = TaskRepository(make_session_factory(engine))
    repo.create_task("task_r", service="order-service", symptom="x")

    tool = ErrorTool(ErrorCode.UPSTREAM_UNAVAILABLE)
    mgr = make_manager(tool, max_retries=2, store=repo, task_id="task_r")
    await mgr.execute("err_tool", json.dumps({}))

    rows = repo.list_executions("task_r")
    assert len(rows) == 1
    assert rows[0]["execution_id"] == "exec_0001"
    assert rows[0]["attempt"] == 3
    assert rows[0]["status"] == "FAILED"
    assert rows[0]["error_code"] == "UPSTREAM_UNAVAILABLE"
    assert "已尝试 3 次" in rows[0]["message"]
