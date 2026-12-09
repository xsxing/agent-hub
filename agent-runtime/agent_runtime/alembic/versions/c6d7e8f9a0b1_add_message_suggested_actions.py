"""add nullable message suggested actions

Revision ID: c6d7e8f9a0b1
Revises: a1b2c3d4e5f6
Create Date: 2026-12-09

messages 增加可空 JSONB ``suggested_actions``：保存 completed 助手消息的
建议动作 ``[{action, label, message}]``，供历史恢复；无建议时为空数组。
旧消息、用户消息与非 completed 的助手消息保持 NULL，不回填。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c6d7e8f9a0b1"
down_revision: str | Sequence[str] | None = "a1b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "messages",
        sa.Column("suggested_actions", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("messages", "suggested_actions")
