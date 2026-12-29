"""任务、执行、事件、报告和证据五张表。

为什么这样拆？
agent_task / tool_execution / task_event / incident_report / evidence 就能回答
"任务跑过没有、每一步花了多久、最后结论和依据是什么"。
证据单独存表，方便后续评估、审计和按证据回溯原始工具调用。

两个刻意的设计：
1. 状态列存字符串（Enum 的 value），不存 Enum 对象 —— 换库、看表都直观。
2. tool_execution 的主键是 (task_id, execution_id) 组合键：
   ExecutionManager 每个任务都从 exec_0001 开始编号，单靠 execution_id 会撞车。
"""

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.persistence.db import Base


def utcnow() -> datetime:
    """库里统一存朴素 UTC 时间（MySQL 的 DATETIME 不带时区）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class AgentTask(Base):
    __tablename__ = "agent_task"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(255), default="")
    service: Mapped[str] = mapped_column(String(128))
    environment: Mapped[str] = mapped_column(String(64), default="local")
    symptom: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="CREATED", index=True)
    created_by: Mapped[str] = mapped_column(String(64), default="anonymous")
    budget_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ToolExecution(Base):
    __tablename__ = "tool_execution"

    task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_task.id"), primary_key=True, index=True,
    )
    execution_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tool_name: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32))
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_json: Mapped[str] = mapped_column(Text)
    output_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)


class TaskEvent(Base):
    __tablename__ = "task_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_task.id"), index=True,
    )
    event_type: Mapped[str] = mapped_column(String(64))
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class IncidentReport(Base):
    __tablename__ = "incident_report"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_task.id"), unique=True,
    )
    service: Mapped[str] = mapped_column(String(128))
    root_cause_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    claims_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    findings_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    open_claim_ids_json: Mapped[list[str]] = mapped_column(JSON)
    timeline_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    recommendations_json: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True
    )
    limitations_json: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    meta_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EvidenceRecord(Base):
    __tablename__ = "evidence"

    task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_task.id"), primary_key=True, index=True,
    )
    evidence_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(128))
    observation: Mapped[str] = mapped_column(Text)
    claim_id: Mapped[str] = mapped_column(String(32))
    stance: Mapped[str] = mapped_column(String(32))
    query_text: Mapped[str] = mapped_column(Text, default="")
    time_range: Mapped[str] = mapped_column(Text, default="")
    raw_ref: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
