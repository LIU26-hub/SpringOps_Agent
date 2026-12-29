"""UNKNOWN 对账：进程崩溃留下的 RUNNING 记录怎么收尾（文档 10.4 / 9.6）。

为什么不能把 RUNNING 直接改成 FAILED？
  FAILED 意味着"确定没成功"。模型看到 FAILED 可能换个参数重来，恢复器可能重放 ——
  但对有副作用的工具（发通知、写文件），"没成功"是没验证过的猜测。
为什么也不能改成 SUCCEEDED？
  它可能根本没执行完，结果数据不存在，标成功等于编造。
所以先标 UNKNOWN（结果未知），再请工具自己的 reconcile() 钩子确认（只读查询可重查，
写操作可对比目标状态）；钩子给不出确定答案就保持 UNKNOWN，留给人工核查。
"""

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.domain.enums import ErrorCode, ExecutionStatus, ToolStatus
from app.harness.tool_registry import ToolRegistry
from app.persistence.repository import TaskRepository


@dataclass
class ReconcileResult:
    task_id: str
    execution_id: str
    tool_name: str
    status: ExecutionStatus
    needs_manual: bool
    reason: str
    claimed: bool = True


class Reconciler:
    """把一条停在 RUNNING 的执行记录对账到确定状态，或明确标为需人工核查。"""

    def __init__(self, registry: ToolRegistry, repo: TaskRepository) -> None:
        self._registry = registry
        self._repo = repo

    async def reconcile(self, row: dict[str, Any]) -> ReconcileResult:
        task_id, execution_id, tool_name = row["task_id"], row["execution_id"], row["tool_name"]

        # 第一步永远是 UNKNOWN：条件更新抢占处理权，先落库，
        # 万一在对账途中又崩了，留下的也是 UNKNOWN 而不是 RUNNING。
        claimed = self._repo.claim_running_execution(
            task_id, execution_id,
            message="进程重启后发现执行停在 RUNNING，结果未知，开始对账",
        )
        if not claimed:
            current = self._repo.get_execution(task_id, execution_id)
            status = ExecutionStatus(current["status"]) if current else ExecutionStatus.UNKNOWN
            return ReconcileResult(
                task_id, execution_id, tool_name, status, False,
                "未获得对账处理权：该执行记录已被其他 Worker 接管或已离开 RUNNING",
                claimed=False,
            )

        tool = self._registry.lookup(tool_name)
        if tool is None:
            return self._manual(task_id, execution_id, tool_name,
                                f"工具 {tool_name} 未注册，无法对账，需人工核查")
        try:
            # 只调 reconcile 钩子，绝不调 execute 重放
            status = await tool.reconcile(self._payload(row))
        except Exception as exc:            # noqa: BLE001
            return self._manual(task_id, execution_id, tool_name,
                                f"对账钩子异常：{type(exc).__name__}，需人工核查")
        if status is ToolStatus.UNKNOWN:
            return self._manual(task_id, execution_id, tool_name,
                                "工具对账后仍无法确认结果，需人工核查")

        final = ExecutionStatus(status.value)
        self._repo.update_execution_outcome(
            task_id, execution_id, status=final, error_code=None,
            message=f"崩溃恢复对账确认：{final.value}",
            finished_at=datetime.now(timezone.utc),
        )
        return ReconcileResult(task_id, execution_id, tool_name, final, False,
                               f"对账确认 {final.value}")

    def _manual(self, task_id: str, execution_id: str, tool_name: str,
                reason: str) -> ReconcileResult:
        self._repo.update_execution_outcome(
            task_id, execution_id,
            status=ExecutionStatus.UNKNOWN, error_code=ErrorCode.UNKNOWN_OUTCOME,
            message=reason,
        )
        return ReconcileResult(task_id, execution_id, tool_name,
                               ExecutionStatus.UNKNOWN, True, reason)

    @staticmethod
    def _payload(row: dict[str, Any]) -> dict[str, Any]:
        """交给 reconcile 钩子的现场信息。arguments 尽量还原成调用时的字典。"""
        try:
            arguments: Any = json.loads(row["input_json"])
        except (TypeError, json.JSONDecodeError):
            arguments = row["input_json"]
        return {
            "task_id": row["task_id"],
            "execution_id": row["execution_id"],
            "tool_name": row["tool_name"],
            "arguments": arguments,
            "started_at": row["started_at"],
        }
