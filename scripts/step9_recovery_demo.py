"""第 9 步（崩溃恢复）：演示重启后如何收尾停在 RUNNING 的任务。

跑法：  python scripts\\step9_recovery_demo.py
不依赖 MySQL / LLM：在临时 SQLite 库里造一份"进程死在半路"的数据，
然后跑 RecoveryManager，断言：
  1. 工具的 execute 没有被二次执行（对账只调 reconcile 钩子）
  2. 实现对账的写操作工具被确认，没实现对账的工具保持 UNKNOWN 并写进任务事件
"""

import asyncio
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine

from app.domain.enums import ExecutionStatus, TaskStatus, ToolStatus
from app.harness.execution_manager import ExecutionRecord
from app.harness.recovery import RecoveryManager
from app.harness.tool_registry import ToolRegistry
from app.persistence.db import Base, make_session_factory
from app.persistence.repository import TaskRepository
from app.tools.base import AgentTool, ToolResult


class WriteReportTool(AgentTool):
    """实现了 reconcile 的写操作工具：只读核对上次确实写成功了。"""

    name = "write_report"
    description = "写诊断报告到外部系统"
    input_schema = {"type": "object", "properties": {}}

    def __init__(self) -> None:
        self.executed = 0

    async def execute(self, **kwargs):
        self.executed += 1
        return ToolResult(status=ToolStatus.SUCCEEDED)

    async def reconcile(self, payload: dict) -> ToolStatus:
        print(f"  [reconcile] 只读核对 {payload['tool_name']}，参数 {payload['arguments']}")
        return ToolStatus.SUCCEEDED


class NotifyTool(AgentTool):
    """没实现 reconcile 的工具：走基类默认，结果未知，留给人工核查。"""

    name = "send_notify"
    description = "给值班群发通知"
    input_schema = {"type": "object", "properties": {}}

    async def execute(self, **kwargs):
        return ToolResult(status=ToolStatus.SUCCEEDED)


async def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine = create_engine(f"sqlite:///{Path(tmp, 'recovery_demo.db').as_posix()}")
        Base.metadata.create_all(engine)
        repo = TaskRepository(make_session_factory(engine))

        # 模拟崩溃现场：任务 RUNNING，两条执行记录停在 RUNNING
        repo.create_task("task_crash_demo", service="order-service", symptom="5xx 升高")
        repo.set_status("task_crash_demo", TaskStatus.RUNNING)
        repo.start_execution("task_crash_demo", ExecutionRecord(
            execution_id="exec_0001", tool_name="write_report",
            arguments='{"target": "redis"}',
            status=ExecutionStatus.RUNNING,
            started_at=datetime.now(timezone.utc),
        ))
        repo.start_execution("task_crash_demo", ExecutionRecord(
            execution_id="exec_0002", tool_name="send_notify",
            arguments='{"channel": "oncall"}',
            status=ExecutionStatus.RUNNING,
            started_at=datetime.now(timezone.utc),
        ))

        print("== 重启前 ==")
        print("任务状态：", repo.get_task("task_crash_demo")["status"])
        for e in repo.list_executions("task_crash_demo"):
            print(f"  {e['execution_id']} {e['tool_name']}: {e['status']}")

        tool = WriteReportTool()
        registry = ToolRegistry()
        registry.register(tool)
        registry.register(NotifyTool())

        print("\n== 启动 RecoveryManager.recover() ==")
        report = await RecoveryManager(registry, repo).recover()
        for r in report.reconciled:
            tag = "需人工核查" if r.needs_manual else "已确认"
            print(f"  {r.execution_id} {r.tool_name}: {r.status.value}（{tag}） {r.reason}")
        print("落为 FAILED 的任务：", report.tasks_failed)

        print("\n== 重启后 ==")
        task = repo.get_task("task_crash_demo")
        print(f"任务状态：{task['status']}  finished_at={task['finished_at']}")
        for e in repo.list_executions("task_crash_demo"):
            print(f"  {e['execution_id']} {e['tool_name']}: {e['status']} "
                  f"error_code={e['error_code']} finished_at={e['finished_at']}")
        last_event = repo.list_events("task_crash_demo")[-1]
        print("最后一条事件：", last_event["from_status"], "->", last_event["to_status"])
        print("  detail:", last_event["payload"]["detail"])

        assert tool.executed == 0, "对账绝不能重放 execute"
        assert task["status"] == "FAILED"
        executions = {e["execution_id"]: e for e in repo.list_executions("task_crash_demo")}
        assert executions["exec_0001"]["status"] == "SUCCEEDED"
        assert executions["exec_0002"]["status"] == "UNKNOWN"
        assert "exec_0002" in last_event["payload"]["detail"]
        assert repo.list_running_executions() == []
        print("\n断言全部通过：工具未被重放，停在 RUNNING 的任务与执行记录已收尾。")
        engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
