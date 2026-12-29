"""仓储层：任务 / 执行记录 / 事件的读写。

为什么单独一层？
API、后台调查、以后的崩溃恢复三处都要读同一批表。
SQL 全收在这里，别处只调方法 —— 和你 Java 里的 Repository / Mapper 是同一个位置。

每次调用开一个短事务：查完就关连接，不把数据库连接挂在后台任务上。
"""

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.orm import sessionmaker

from app.domain.enums import (
    TERMINAL_TASK_STATUSES,
    ErrorCode,
    ExecutionStatus,
    TaskStatus,
)
from app.domain.report import Report
from app.harness.execution_manager import ExecutionRecord
from app.persistence.models import (
    AgentTask,
    EvidenceRecord,
    IncidentReport,
    TaskEvent,
    ToolExecution,
    utcnow,
)


def _naive_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _iso(dt: datetime | None) -> str | None:
    return dt.replace(microsecond=0).isoformat() + "Z" if dt else None


def _task_dict(row: AgentTask) -> dict[str, Any]:
    return {
        "id": row.id, "title": row.title, "service": row.service,
        "environment": row.environment, "symptom": row.symptom,
        "status": row.status, "created_by": row.created_by,
        "version": row.version, "created_at": _iso(row.created_at),
        "finished_at": _iso(row.finished_at),
    }


def _execution_dict(r: ToolExecution) -> dict[str, Any]:
    return {
        "task_id": r.task_id, "execution_id": r.execution_id,
        "tool_name": r.tool_name, "status": r.status, "attempt": r.attempt,
        "error_code": r.error_code, "message": r.message,
        "input_json": r.input_json, "output_json": r.output_json,
        "started_at": _iso(r.started_at), "finished_at": _iso(r.finished_at),
        "duration_ms": r.duration_ms, "version": r.version,
    }


def report_payload(report: Report) -> dict[str, Any]:
    """把 Report 拍平成一个字典，存库和 API 返回都用它，保证两处口径一致。"""
    return {
        "service": report.service,
        "root_cause_id": report.root_cause_id,
        "claims": [{"claim_id": c.claim_id, "text": c.text} for c in report.candidate_claims],
        "findings": [
            {
                "claim_id": f.claim_id,
                "verdict": f.verdict.value,
                "evidence_ids": list(f.evidence_ids),
                "confidence": f.confidence.value,
                "rationale": f.rationale,
            }
            for f in report.findings
        ],
        "open_claim_ids": list(report.open_claim_ids),
        "evidence": [
            {
                "evidence_id": e.evidence_id,
                "source": e.source,
                "observation": e.observation,
                "claim_id": e.claim_id,
                "stance": e.stance.value,
                "query": e.query,
                "time_range": e.time_range,
                "raw_ref": e.raw_ref,
            }
            for e in report.evidence
        ],
        "timeline": [dict(item) for item in report.timeline],
        "recommendations": [dict(item) for item in report.recommendations],
        "limitations": list(report.limitations),
    }


def _evidence_dict(row: EvidenceRecord) -> dict[str, Any]:
    return {
        "evidence_id": row.evidence_id,
        "source": row.source,
        "observation": row.observation,
        "claim_id": row.claim_id,
        "stance": row.stance,
        "query": row.query_text,
        "time_range": row.time_range,
        "raw_ref": row.raw_ref,
        "created_at": _iso(row.created_at),
    }


def _parse_arguments(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw


def _execution_trace_dict(row: ToolExecution) -> dict[str, Any]:
    return {
        "execution_id": row.execution_id,
        "tool_name": row.tool_name,
        "arguments": _parse_arguments(row.input_json),
        "status": row.status,
        "error_code": row.error_code,
        "message": row.message,
        "attempt": row.attempt,
        "started_at": _iso(row.started_at),
        "finished_at": _iso(row.finished_at),
        "duration_ms": row.duration_ms,
    }


def _build_hypotheses(
    claims: list[dict[str, Any]],
    findings: list[dict[str, Any]],
    open_claim_ids: list[str],
) -> list[dict[str, Any]]:
    findings_by_id = {
        str(item.get("claim_id")): item for item in findings if isinstance(item, dict)
    }
    open_ids = set(open_claim_ids)
    hypotheses: list[dict[str, Any]] = []
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        claim_id = str(claim.get("claim_id") or "")
        finding = findings_by_id.get(claim_id)
        if finding is not None:
            status = "accepted" if finding.get("verdict") == "accept" else "rejected"
        elif claim_id in open_ids:
            status = "open"
        else:
            status = "untested"
        hypotheses.append({
            "claim_id": claim_id,
            "text": str(claim.get("text") or ""),
            "status": status,
            "verdict": finding.get("verdict") if finding else None,
            "confidence": finding.get("confidence") if finding else None,
            "evidence_ids": list(finding.get("evidence_ids") or []) if finding else [],
            "rationale": str(finding.get("rationale") or "") if finding else "",
        })
    return hypotheses


class TaskRepository:
    def __init__(self, session_factory: sessionmaker) -> None:
        self._sf = session_factory

    # ------------------------------------------------------------ 任务
    def ping(self) -> bool:
        try:
            with self._sf() as session:
                session.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    def create_task(self, task_id: str, *, service: str, symptom: str,
                    title: str = "", environment: str = "local") -> None:
        with self._sf() as session:
            session.add(AgentTask(
                id=task_id, title=title or symptom[:80], service=service,
                environment=environment, symptom=symptom,
                status=TaskStatus.CREATED.value,
            ))
            session.add(TaskEvent(
                task_id=task_id, event_type="status_changed",
                from_status=None, to_status=TaskStatus.CREATED.value,
            ))
            session.commit()

    def set_status(self, task_id: str, to_status: TaskStatus, *,
                   detail: str | None = None) -> None:
        with self._sf() as session:
            task = session.get(AgentTask, task_id)
            if task is None:
                raise KeyError(f"任务 {task_id} 不存在")
            old = task.status
            task.status = to_status.value
            task.version += 1
            task.finished_at = utcnow() if to_status in TERMINAL_TASK_STATUSES else None
            session.add(TaskEvent(
                task_id=task_id, event_type="status_changed",
                from_status=old, to_status=to_status.value,
                payload={"detail": detail} if detail else None,
            ))
            session.commit()

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._sf() as session:
            row = session.get(AgentTask, task_id)
            return _task_dict(row) if row is not None else None

    def mark_task_failed_if_unfinished(self, task_id: str, *, detail: str) -> bool:
        """启动恢复专用：只有还没到终态的任务才能被改成 FAILED。

        条件更新 + version 乐观锁避免两个恢复 Worker 同时给同一任务写两次终态事件，
        也避免恢复扫描和后台调查并发时把刚完成的任务覆盖成 FAILED。
        """
        terminal = [s.value for s in TERMINAL_TASK_STATUSES]
        with self._sf() as session:
            row = session.get(AgentTask, task_id)
            if row is None or row.status in terminal:
                return False
            old_status, version = row.status, row.version
            result = session.execute(
                update(AgentTask)
                .where(
                    AgentTask.id == task_id,
                    AgentTask.status == old_status,
                    AgentTask.status.not_in(terminal),
                    AgentTask.version == version,
                )
                .values(
                    status=TaskStatus.FAILED.value,
                    version=version + 1,
                    finished_at=utcnow(),
                )
            )
            if result.rowcount != 1:
                session.rollback()
                return False
            session.add(TaskEvent(
                task_id=task_id, event_type="status_changed",
                from_status=old_status, to_status=TaskStatus.FAILED.value,
                payload={"detail": detail},
            ))
            session.commit()
            return True

    def list_unfinished_tasks(self) -> list[dict[str, Any]]:
        """所有还没到终态的任务 —— 崩溃恢复时它们不可能再有人推进。"""
        with self._sf() as session:
            rows = session.scalars(
                select(AgentTask)
                .where(AgentTask.status.not_in([s.value for s in TERMINAL_TASK_STATUSES]))
                .order_by(AgentTask.created_at, AgentTask.id)
            ).all()
            return [_task_dict(r) for r in rows]

    def list_events(self, task_id: str) -> list[dict[str, Any]]:
        with self._sf() as session:
            rows = session.scalars(
                select(TaskEvent).where(TaskEvent.task_id == task_id).order_by(TaskEvent.id)
            ).all()
            return [
                {
                    "id": r.id, "event_type": r.event_type,
                    "from_status": r.from_status, "to_status": r.to_status,
                    "payload": r.payload, "created_at": _iso(r.created_at),
                }
                for r in rows
            ]

    # ------------------------------------------------------------ 执行记录
    def start_execution(self, task_id: str, record: ExecutionRecord) -> None:
        """执行之前先落一条 RUNNING 记录（文档 10.4：进程崩了它就是恢复的起点）。"""
        with self._sf() as session:
            session.add(ToolExecution(
                task_id=task_id, execution_id=record.execution_id,
                tool_name=record.tool_name, status=record.status.value,
                attempt=record.attempt,
                input_json=record.arguments,
                started_at=_naive_utc(record.started_at) or utcnow(),
            ))
            session.commit()

    def finish_execution(self, task_id: str, record: ExecutionRecord) -> None:
        with self._sf() as session:
            row = session.get(ToolExecution, (task_id, record.execution_id))
            if row is None:
                return
            row.status = record.status.value
            row.attempt = record.attempt
            row.error_code = record.error_code.value if record.error_code else None
            row.message = record.message
            row.output_json = record.output_json
            row.finished_at = _naive_utc(record.finished_at)
            row.duration_ms = record.duration_ms
            row.version += 1
            session.commit()

    def list_executions(self, task_id: str) -> list[dict[str, Any]]:
        with self._sf() as session:
            rows = session.scalars(
                select(ToolExecution).where(ToolExecution.task_id == task_id)
                .order_by(ToolExecution.started_at, ToolExecution.execution_id)
            ).all()
            return [_execution_dict(r) for r in rows]

    def list_running_executions(self) -> list[dict[str, Any]]:
        """跨任务找出所有还停在 RUNNING 的执行记录 —— 崩溃恢复的入口。"""
        with self._sf() as session:
            rows = session.scalars(
                select(ToolExecution)
                .where(ToolExecution.status == ExecutionStatus.RUNNING.value)
                .order_by(ToolExecution.started_at, ToolExecution.execution_id)
            ).all()
            return [_execution_dict(r) for r in rows]

    def claim_running_execution(self, task_id: str, execution_id: str, *,
                                message: str) -> bool:
        """原子抢占一条停在 RUNNING 的执行记录并先落成 UNKNOWN。

        只有把 RUNNING 成功改成 UNKNOWN 的那个 Worker 返回 True，
        拿到后续调用 reconcile() 钩子的处理权；其他 Worker 返回 False 并跳过。
        """
        with self._sf() as session:
            result = session.execute(
                update(ToolExecution)
                .where(
                    ToolExecution.task_id == task_id,
                    ToolExecution.execution_id == execution_id,
                    ToolExecution.status == ExecutionStatus.RUNNING.value,
                )
                .values(
                    status=ExecutionStatus.UNKNOWN.value,
                    error_code=ErrorCode.UNKNOWN_OUTCOME.value,
                    message=message,
                    version=ToolExecution.version + 1,
                )
            )
            session.commit()
            return result.rowcount == 1

    def get_execution(self, task_id: str, execution_id: str) -> dict[str, Any] | None:
        with self._sf() as session:
            row = session.get(ToolExecution, (task_id, execution_id))
            return _execution_dict(row) if row is not None else None

    def update_execution_outcome(self, task_id: str, execution_id: str, *,
                                 status: ExecutionStatus,
                                 error_code: ErrorCode | None = None,
                                 message: str | None = None,
                                 finished_at: datetime | None = None) -> bool:
        """对账专用：改写一条已存在执行记录的状态。找不到返回 False。"""
        with self._sf() as session:
            row = session.get(ToolExecution, (task_id, execution_id))
            if row is None:
                return False
            row.status = status.value
            row.error_code = error_code.value if error_code else None
            row.message = message
            if finished_at is not None:
                row.finished_at = _naive_utc(finished_at)
            row.version += 1
            session.commit()
            return True

    # ------------------------------------------------------------ 报告与证据
    def save_report(self, task_id: str, report: Report,
                    meta: dict[str, Any] | None = None) -> None:
        payload = report_payload(report)
        with self._sf() as session:
            session.add(IncidentReport(
                task_id=task_id, service=report.service,
                root_cause_id=report.root_cause_id,
                claims_json=payload["claims"],
                findings_json=payload["findings"],
                open_claim_ids_json=payload["open_claim_ids"],
                timeline_json=payload["timeline"],
                recommendations_json=payload["recommendations"],
                limitations_json=payload["limitations"],
                meta_json=meta,
            ))
            for position, evidence in enumerate(payload["evidence"]):
                session.add(EvidenceRecord(
                    task_id=task_id,
                    evidence_id=evidence["evidence_id"],
                    position=position,
                    source=evidence["source"],
                    observation=evidence["observation"],
                    claim_id=evidence["claim_id"],
                    stance=evidence["stance"],
                    query_text=evidence["query"],
                    time_range=evidence["time_range"],
                    raw_ref=evidence["raw_ref"],
                ))
            session.add(TaskEvent(
                task_id=task_id, event_type="report_saved",
                payload={"root_cause_id": report.root_cause_id},
            ))
            session.commit()

    def list_evidence(self, task_id: str) -> list[dict[str, Any]]:
        with self._sf() as session:
            rows = session.scalars(
                select(EvidenceRecord).where(EvidenceRecord.task_id == task_id)
                .order_by(EvidenceRecord.position, EvidenceRecord.evidence_id)
            ).all()
            return [_evidence_dict(r) for r in rows]

    def get_report(self, task_id: str) -> dict[str, Any] | None:
        with self._sf() as session:
            row = session.scalar(
                select(IncidentReport).where(IncidentReport.task_id == task_id)
            )
            if row is None:
                return None
            task = session.get(AgentTask, task_id)
            executions = session.scalars(
                select(ToolExecution).where(ToolExecution.task_id == task_id)
                .order_by(ToolExecution.started_at, ToolExecution.execution_id)
            ).all()
            evidence_rows = session.scalars(
                select(EvidenceRecord).where(EvidenceRecord.task_id == task_id)
                .order_by(EvidenceRecord.position, EvidenceRecord.evidence_id)
            ).all()
            claims = row.claims_json or []
            findings = row.findings_json or []
            open_claim_ids = row.open_claim_ids_json or []
            return {
                "task_id": row.task_id,
                "service": row.service,
                "incident_summary": {
                    "task_id": row.task_id,
                    "service": task.service if task else row.service,
                    "environment": task.environment if task else "",
                    "symptom": task.symptom if task else "",
                    "status": task.status if task else None,
                    "time_range": {
                        "start": _iso(task.created_at) if task else None,
                        "end": _iso(task.finished_at) if task else None,
                    },
                },
                "root_cause_id": row.root_cause_id,
                "timeline": row.timeline_json or [],
                "findings": findings,
                "hypotheses": _build_hypotheses(claims, findings, open_claim_ids),
                "evidence": [_evidence_dict(e) for e in evidence_rows],
                "recommendations": row.recommendations_json or [],
                "limitations": row.limitations_json or [],
                "execution_trace": [_execution_trace_dict(e) for e in executions],
                "claims": claims,
                "open_claim_ids": open_claim_ids,
                "meta": row.meta_json,
                "created_at": _iso(row.created_at),
            }
