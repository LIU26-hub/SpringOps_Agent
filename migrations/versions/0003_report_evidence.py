"""新增证据表，并为报告补充时间线、建议和限制字段。

Revision ID: 0003_report_evidence
Revises: 0002_add_attempt
Create Date: 2026-12-29
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_report_evidence"
down_revision: Union[str, Sequence[str], None] = "0002_add_attempt"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evidence",
        sa.Column("task_id", sa.String(64), sa.ForeignKey("agent_task.id"), primary_key=True),
        sa.Column("evidence_id", sa.String(32), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(128), nullable=False),
        sa.Column("observation", sa.Text(), nullable=False),
        sa.Column("claim_id", sa.String(32), nullable=False),
        sa.Column("stance", sa.String(32), nullable=False),
        sa.Column("query_text", sa.Text(), nullable=False),
        sa.Column("time_range", sa.Text(), nullable=False),
        sa.Column("raw_ref", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_evidence_task_id", "evidence", ["task_id"])

    op.add_column(
        "incident_report",
        sa.Column("timeline_json", sa.JSON(), nullable=True),
    )
    op.add_column(
        "incident_report",
        sa.Column("recommendations_json", sa.JSON(), nullable=True),
    )
    op.add_column(
        "incident_report",
        sa.Column("limitations_json", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("incident_report", "limitations_json")
    op.drop_column("incident_report", "recommendations_json")
    op.drop_column("incident_report", "timeline_json")
    op.drop_index("ix_evidence_task_id", table_name="evidence")
    op.drop_table("evidence")
