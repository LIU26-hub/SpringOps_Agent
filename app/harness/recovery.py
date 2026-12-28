"""崩溃恢复：服务重启时把上一个进程留下的半截任务收尾（文档 9.6 / 10.4）。

进程死掉时，内存里的调查协程、TaskControl、临时状态全没了，
但库里还留着一批"看起来还在跑"的记录。新进程启动后先扫一遍：

1. 所有停在 RUNNING 的执行记录 → 逐条交给 Reconciler 对账。
   只调工具的 reconcile() 钩子，绝不调 execute() 重放。
2. 所有还没到终态的任务（CREATED / RUNNING / WAITING_APPROVAL）→ 统一标 FAILED。
   它们的后台协程随旧进程一起消失了，永远不会再有人推进；
   task_event 的 detail 里写明中断前停在哪、哪些执行结果未知需要人工核查。

为什么先对账再关任务？
事件的 detail 要带上"哪几条执行结果未知"，必须先拿到对账结论才能写准确。
"""

from dataclasses import dataclass, field

from app.domain.enums import TaskStatus
from app.harness.reconciler import ReconcileResult, Reconciler
from app.harness.tool_registry import ToolRegistry
from app.persistence.repository import TaskRepository


@dataclass
class RecoveryReport:
    """一次启动恢复的结果汇总，启动日志和测试都看它。"""

    reconciled: list[ReconcileResult] = field(default_factory=list)
    tasks_failed: list[str] = field(default_factory=list)

    @property
    def needs_manual(self) -> list[ReconcileResult]:
        return [r for r in self.reconciled if r.needs_manual]


class RecoveryManager:
    def __init__(self, registry: ToolRegistry, repo: TaskRepository) -> None:
        self._repo = repo
        self._reconciler = Reconciler(registry, repo)

    async def recover(self) -> RecoveryReport:
        report = RecoveryReport()

        for row in self._repo.list_running_executions():
            report.reconciled.append(await self._reconciler.reconcile(row))

        manual_by_task: dict[str, list[str]] = {}
        for r in report.needs_manual:
            manual_by_task.setdefault(r.task_id, []).append(
                f"{r.execution_id}({r.tool_name})"
            )

        for task in self._repo.list_unfinished_tasks():
            task_id = task["id"]
            detail = f"服务重启恢复：任务停在 {task['status']}，已标记失败"
            if task_id in manual_by_task:
                detail += ("；以下执行结果未知，需人工核查："
                           + "、".join(manual_by_task[task_id]))
            self._repo.set_status(task_id, TaskStatus.FAILED, detail=detail)
            report.tasks_failed.append(task_id)

        return report
