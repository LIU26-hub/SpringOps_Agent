"""tool_execution 增加 attempt 列（第几次尝试）

Revision ID: 0002_add_attempt
Revises: 0001_initial
Create Date: 2026-12-24
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_add_attempt"
down_revision: Union[str, Sequence[str], None] = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 已有行必须是 1（NOT NULL 列没默认值加不上去），所以给个 server_default
    op.add_column(
        "tool_execution",
        sa.Column("attempt", sa.Integer(), nullable=False, server_default=sa.text("1")),
    )


def downgrade() -> None:
    op.drop_column("tool_execution", "attempt")
