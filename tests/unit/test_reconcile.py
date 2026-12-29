"""UNKNOWN 对账的离线测试（第 3 步第 2 小步）。

场景：进程在执行工具时死掉，库里留下一条 RUNNING 记录。
恢复时先标 UNKNOWN，再调工具 reconcile() 确认；绝不调 execute 重放。
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.domain.enums import ErrorCode, ExecutionStatus, ToolStatus
from app.harness.execution_manager import ExecutionRecord
from app.harness.reconciler import Reconciler
from app.harness.tool_registry import ToolRegistry
from app.persistence.db import Base, make_session_factory
from app.persistence.repository import TaskRepository
from app.tools.base import AgentTool, ToolResult


class ReconcilingTool(AgentTool):
    """reconcile 返回预设状态；同时统计 execute 有没有被误调（重放）。"""

    name = "write_report"
    description = "演示用：对一个外部目标做写操作"
    input_schema = {"type": "object", "properties": {}}

    def __init__(self, result_status: ToolStatus = ToolStatus.SUCCEEDED,
                 error: Exception | None = None) -> None:
        self.result_status = result_status
        self.error = error
        self.executed = 0
        self.payloads: list[dict] = []

    async def execute(self, **kwargs):
        self.executed += 1
        return ToolResult(status=ToolStatus.SUCCEEDED)

    async def reconcile(self, payload: dict) -> ToolStatus:
        self.payloads.append(payload)
        if self.error is not None:
            raise self.error
        return self.result_status


class SilentTool(AgentTool):
    """不覆写 reconcile，走基类默认实现（返回 UNKNOWN）。"""

    name = "write_report"
    description = "默认对账"
    input_schema = {"type": "object", "properties": {}}

    def __init__(self) -> None:
        self.executed = 0

    async def execute(self, **kwargs):
        self.executed += 1
        return ToolResult(status=ToolStatus.SUCCEEDED)


def make_repo() -> TaskRepository:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return TaskRepository(make_session_factory(engine))


def make_stuck_row(repo: TaskRepository) -> dict:
    """模拟进程在执行途中死掉：库里只留一条 RUNNING 记录。"""
    repo.create_task("task_x", service="order-service", symptom="x")
    repo.start_execution("task_x", ExecutionRecord(
        execution_id="exec_0001", tool_name="write_report",
        arguments='{"target": "redis"}', status=ExecutionStatus.RUNNING,
    ))
    rows = repo.list_running_executions()
    assert len(rows) == 1
    return rows[0]


@pytest.mark.parametrize("tool_status,expected", [
    (ToolStatus.SUCCEEDED, "SUCCEEDED"),
    (ToolStatus.FAILED, "FAILED"),
    (ToolStatus.NO_DATA, "NO_DATA"),
])
async def test_reconcile_confirms_outcome_without_replaying_tool(tool_status, expected):
    repo = make_repo()
    row = make_stuck_row(repo)
    tool = ReconcilingTool(result_status=tool_status)
    registry = ToolRegistry()
    registry.register(tool)

    result = await Reconciler(registry, repo).reconcile(row)

    assert result.status is ExecutionStatus(expected)
    assert result.needs_manual is False
    assert result.claimed is True
    assert tool.executed == 0                       # 绝不重放 execute
    assert len(tool.payloads) == 1
    payload = tool.payloads[0]
    assert payload["task_id"] == "task_x"
    assert payload["execution_id"] == "exec_0001"
    assert payload["tool_name"] == "write_report"
    assert payload["arguments"] == {"target": "redis"}
    assert payload["started_at"] is not None

    saved = repo.list_executions("task_x")[0]
    assert saved["status"] == expected
    assert saved["error_code"] is None
    assert saved["finished_at"] is not None
    assert "对账确认" in saved["message"]
    assert repo.list_running_executions() == []


async def test_default_reconcile_leaves_unknown_and_flags_for_manual_check():
    repo = make_repo()
    row = make_stuck_row(repo)
    tool = SilentTool()
    registry = ToolRegistry()
    registry.register(tool)

    result = await Reconciler(registry, repo).reconcile(row)

    assert result.status is ExecutionStatus.UNKNOWN
    assert result.needs_manual is True
    assert "人工核查" in result.reason
    assert tool.executed == 0

    saved = repo.list_executions("task_x")[0]
    assert saved["status"] == "UNKNOWN"
    assert saved["error_code"] == ErrorCode.UNKNOWN_OUTCOME.value
    assert saved["finished_at"] is None             # 没确认结束，不算完成
    assert "人工核查" in saved["message"]
    assert repo.list_running_executions() == []     # 不再停在 RUNNING


async def test_missing_tool_keeps_unknown_and_needs_manual():
    repo = make_repo()
    row = make_stuck_row(repo)

    result = await Reconciler(ToolRegistry(), repo).reconcile(row)

    assert result.status is ExecutionStatus.UNKNOWN
    assert result.needs_manual is True
    assert "未注册" in result.reason
    saved = repo.list_executions("task_x")[0]
    assert saved["status"] == "UNKNOWN"
    assert saved["error_code"] == "UNKNOWN_OUTCOME"


async def test_reconcile_hook_exception_keeps_unknown_instead_of_crashing():
    repo = make_repo()
    row = make_stuck_row(repo)
    tool = ReconcilingTool(error=RuntimeError("provider down"))
    registry = ToolRegistry()
    registry.register(tool)

    result = await Reconciler(registry, repo).reconcile(row)

    assert result.status is ExecutionStatus.UNKNOWN
    assert result.needs_manual is True
    assert "RuntimeError" in result.reason
    saved = repo.list_executions("task_x")[0]
    assert saved["status"] == "UNKNOWN"
    assert "RuntimeError" in saved["message"]


def test_update_execution_outcome_returns_false_for_missing_row():
    repo = make_repo()
    assert repo.update_execution_outcome(
        "task_x", "exec_9999", status=ExecutionStatus.UNKNOWN,
    ) is False


async def test_two_workers_reconcile_same_execution_only_one_gets_ownership():
    repo = make_repo()
    row = make_stuck_row(repo)
    first_tool = ReconcilingTool()
    second_tool = ReconcilingTool()
    first_registry = ToolRegistry()
    first_registry.register(first_tool)
    second_registry = ToolRegistry()
    second_registry.register(second_tool)

    first = await Reconciler(first_registry, repo).reconcile(row)
    second = await Reconciler(second_registry, repo).reconcile(row)

    assert first.claimed is True
    assert second.claimed is False
    assert second.needs_manual is False
    assert second.status is ExecutionStatus.SUCCEEDED
    assert "未获得对账处理权" in second.reason
    assert len(first_tool.payloads) == 1
    assert second_tool.payloads == []
    assert first_tool.executed == 0
    assert second_tool.executed == 0
    saved = repo.list_executions("task_x")[0]
    assert saved["status"] == "SUCCEEDED"
    assert saved["version"] == 3                   # 抢占一次 + 对账确认一次
