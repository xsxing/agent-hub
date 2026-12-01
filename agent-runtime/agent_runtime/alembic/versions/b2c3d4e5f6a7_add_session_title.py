"""add nullable session title

Revision ID: b2c3d4e5f6a7
Revises: f1a2b3c4d5e6
Create Date: 2026-12-01

对应 design D3/D8：sessions 增加可空 ``title`` 列，用于保存 AI 生成或用户手动
设置的会话标题。迁移只加列，不回填历史会话；读取侧在标题为空时回退到首条
用户消息。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b2c3d4e5f6a7"
down_revision: str | Sequence[str] | None = "f1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("title", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("sessions", "title")
