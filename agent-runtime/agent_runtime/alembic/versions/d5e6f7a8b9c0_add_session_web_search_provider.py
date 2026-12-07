"""add session web search provider

Revision ID: d5e6f7a8b9c0
Revises: c4d5e6f7a8b9
Create Date: 2026-12-07

sessions 增加可空的 ``web_search_provider``：None = 跟随全局 auto；
deepseek / tavily = 该会话强制使用对应搜索服务。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d5e6f7a8b9c0"
down_revision: str | Sequence[str] | None = "c4d5e6f7a8b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("web_search_provider", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("sessions", "web_search_provider")
