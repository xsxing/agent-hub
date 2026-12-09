"""add nullable message skills snapshot

Revision ID: a1b2c3d4e5f6
Revises: f7a8b9c0d1e2
Create Date: 2026-12-09

messages 增加可空 JSONB ``skills``：保存用户消息发送时的本轮技能快照
``[{id, name, title}]``，供历史按轮重建技能标识；旧消息为 NULL，不回填。
快照只用于展示，不改变技能绑定、权限或模型可见范围。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1b2c3d4e5f6"
down_revision: str | Sequence[str] | None = "f7a8b9c0d1e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "messages",
        sa.Column("skills", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("messages", "skills")
