"""崩溃恢复的离线测试（第 3 步第 3 小步）：RecoveryManager + API 启动扫描。"""

import asyncio
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.api.main import create_app
from app.domain.enums import ErrorCode, ExecutionStatus, TaskStatus, ToolStatus
from app.harness.execution_manager import ExecutionRecord
from app.harness.recovery import RecoveryManager
from app.harness.tool_registry import ToolRegistry
from app.persistence.db import Base, make_session_factory
from app.persistence.repository import TaskRepository
from app.tools.base import AgentTool, ToolResult


class ConfirmTool(AgentTool):
    name = "write_report"
    description = "对账确认上次写成功"
    input_schema = {"type": "object", "properties": {}}

    def __init__(self) -> None:
        self.executed = 0
        self.reconciled = 0

    async def execute(self, **kwargs):
        self.executed += 1
        return ToolResult(status=ToolStatus.SUCCEEDED)

    async def reconcile(self, payload: dict) -> ToolStatus:
        self.reconciled += 1
        return ToolStatus.SUCCEEDED


class NotifyTool(AgentTool):
    name = "send_notify"
    description = "不覆写 reconcile（默认 UNKNOWN）"
    input_schema = {"type": "object", "properties": {}}

    async def execute(self, **kwargs):
        return ToolResult(status=ToolStatus.SUCCEEDED)


class GatedConfirmTool(ConfirmTool):
    """reconcile 卡在闸门上，方便测试模拟两个恢复 Worker 同时启动。"""

    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def reconcile(self, payload: dict) -> ToolStatus:
        self.reconciled += 1
        self.entered.set()
        await self.release.wait()
        return ToolStatus.SUCCEEDED


def make_engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return engine


def make_repo(engine=None) -> TaskRepository:
    return TaskRepository(make_session_factory(engine or make_engine()))


def make_registry(*tools: AgentTool) -> ToolRegistry:
    registry = ToolRegistry()
    for t in tools:
        registry.register(t)
    return registry


def seed_crash(repo: TaskRepository, task_id: str, *tool_names: str) -> None:
    """模拟进程死在工具执行中途：任务 RUNNING，外加若干 RUNNING 执行记录。"""
    repo.create_task(task_id, service="order-service", symptom="5xx 升高")
    repo.set_status(task_id, TaskStatus.RUNNING)
    for i, name in enumerate(tool_names, start=1):
        repo.start_execution(task_id, ExecutionRecord(
            execution_id=f"exec_{i:04d}", tool_name=name,
            arguments='{"target": "redis"}', status=ExecutionStatus.RUNNING,
            started_at=datetime.now(timezone.utc),
        ))


async def test_confirmed_execution_is_reconciled_and_task_is_failed():
    repo = make_repo()
    seed_crash(repo, "task_a", "write_report")
    tool = ConfirmTool()

    report = await RecoveryManager(make_registry(tool), repo).recover()

    assert [r.execution_id for r in report.reconciled] == ["exec_0001"]
    assert report.reconciled[0].status is ExecutionStatus.SUCCEEDED
    assert report.reconciled[0].needs_manual is False
    assert report.needs_manual == []
    assert report.tasks_failed == ["task_a"]
    assert tool.executed == 0                          # 只调了 reconcile，没重放 execute

    task = repo.get_task("task_a")
    assert task["status"] == TaskStatus.FAILED.value
    assert task["finished_at"] is not None
    execution = repo.list_executions("task_a")[0]
    assert execution["status"] == "SUCCEEDED"
    assert execution["error_code"] is None
    assert execution["finished_at"] is not None
    event = repo.list_events("task_a")[-1]
    assert (event["from_status"], event["to_status"]) == ("RUNNING", "FAILED")
    detail = event["payload"]["detail"]
    assert "服务重启恢复" in detail
    assert "人工核查" not in detail
    assert repo.list_running_executions() == []


async def test_unconfirmed_execution_stays_unknown_and_event_names_it_for_manual_check():
    repo = make_repo()
    seed_crash(repo, "task_b", "write_report", "send_notify")
    tool = ConfirmTool()

    report = await RecoveryManager(make_registry(tool, NotifyTool()), repo).recover()

    assert [r.execution_id for r in report.needs_manual] == ["exec_0002"]
    assert report.tasks_failed == ["task_b"]
    assert tool.executed == 0

    executions = {e["execution_id"]: e for e in repo.list_executions("task_b")}
    assert executions["exec_0001"]["status"] == "SUCCEEDED"
    assert executions["exec_0002"]["status"] == "UNKNOWN"
    assert executions["exec_0002"]["error_code"] == ErrorCode.UNKNOWN_OUTCOME.value
    assert executions["exec_0002"]["finished_at"] is None

    task = repo.get_task("task_b")
    assert task["status"] == "FAILED"
    detail = repo.list_events("task_b")[-1]["payload"]["detail"]
    assert "行结果未知，需人工核查" in detail
    assert "exec_0002(send_notify)" in detail
    assert "exec_0001" not in detail


async def test_running_task_without_running_execution_is_failed():
    repo = make_repo()
    repo.create_task("task_c", service="order-service", symptom="模型调用中断")
    repo.set_status("task_c", TaskStatus.RUNNING)

    report = await RecoveryManager(make_registry(), repo).recover()

    assert report.reconciled == []
    assert report.tasks_failed == ["task_c"]
    task = repo.get_task("task_c")
    assert task["status"] == "FAILED"
    assert task["version"] == 3                    # CREATED -> RUNNING -> FAILED
    detail = repo.list_events("task_c")[-1]["payload"]["detail"]
    assert "服务重启恢复" in detail and "RUNNING" in detail
    assert "人工核查" not in detail


async def test_created_task_is_failed_but_finished_task_is_left_alone():
    repo = make_repo()
    repo.create_task("task_created", service="order-service", symptom="还没开跑")
    repo.create_task("task_done", service="order-service", symptom="已经完成")
    repo.set_status("task_done", TaskStatus.RUNNING)
    repo.set_status("task_done", TaskStatus.COMPLETED)
    done_events = repo.list_events("task_done")

    report = await RecoveryManager(make_registry(), repo).recover()

    assert report.tasks_failed == ["task_created"]
    assert repo.get_task("task_created")["status"] == "FAILED"
    assert "CREATED" in repo.list_events("task_created")[-1]["payload"]["detail"]
    done = repo.get_task("task_done")
    assert done["status"] == "COMPLETED"
    assert done["version"] == 3
    assert repo.list_events("task_done") == done_events


async def test_two_workers_recovering_same_task_only_one_processes_execution():
    repo = make_repo()
    seed_crash(repo, "task_race", "write_report")
    first_tool = GatedConfirmTool()
    second_tool = ConfirmTool()

    first = asyncio.create_task(
        RecoveryManager(make_registry(first_tool), repo).recover()
    )
    await asyncio.wait_for(first_tool.entered.wait(), timeout=1)

    second_report = await RecoveryManager(make_registry(second_tool), repo).recover()
    first_tool.release.set()
    first_report = await asyncio.wait_for(first, timeout=1)

    assert first_tool.reconciled == 1
    assert second_tool.reconciled == 0
    assert first_tool.executed == 0 and second_tool.executed == 0
    assert [r.claimed for r in first_report.reconciled] == [True]
    assert first_report.reconciled[0].status is ExecutionStatus.SUCCEEDED
    assert second_report.reconciled == []
    assert first_report.tasks_failed == []
    assert second_report.tasks_failed == ["task_race"]

    saved = repo.list_executions("task_race")[0]
    assert saved["status"] == "SUCCEEDED"
    events = repo.list_events("task_race")
    failed_events = [
        e for e in events
        if e["event_type"] == "status_changed" and e["to_status"] == "FAILED"
    ]
    assert len(failed_events) == 1


def test_mark_task_failed_if_unfinished_never_overwrites_terminal_task():
    repo = make_repo()
    repo.create_task("task_done", service="order-service", symptom="已经完成")
    repo.set_status("task_done", TaskStatus.RUNNING)
    repo.set_status("task_done", TaskStatus.COMPLETED)
    events_before = repo.list_events("task_done")

    assert repo.mark_task_failed_if_unfinished("task_done", detail="不应覆盖") is False
    assert repo.get_task("task_done")["status"] == "COMPLETED"
    assert repo.list_events("task_done") == events_before


async def test_api_startup_recovers_stuck_task_from_previous_process():
    engine = make_engine()
    repo = make_repo(engine)
    seed_crash(repo, "task_boot", "query_metrics")
    app = create_app(engine=engine, investigator_factory=lambda *a: None)

    with TestClient(app) as client:
        assert app.state.recovery.tasks_failed == ["task_boot"]
        task = client.get("/api/v1/incidents/task_boot").json()["task"]
        assert task["status"] == "FAILED"
        assert task["finished_at"] is not None

        executions = client.get("/api/v1/incidents/task_boot/executions").json()
        assert [e["status"] for e in executions] == ["UNKNOWN"]
        assert executions[0]["error_code"] == "UNKNOWN_OUTCOME"
        assert executions[0]["finished_at"] is None

        events = client.get("/api/v1/incidents/task_boot/events").json()
        assert [(e["from_status"], e["to_status"])
                for e in events if e["event_type"] == "status_changed"] == [
            (None, "CREATED"), ("CREATED", "RUNNING"), ("RUNNING", "FAILED"),
        ]
        detail = events[-1]["payload"]["detail"]
        assert "exec_0001(query_metrics)" in detail and "人工核查" in detail
        assert repo.list_running_executions() == []
