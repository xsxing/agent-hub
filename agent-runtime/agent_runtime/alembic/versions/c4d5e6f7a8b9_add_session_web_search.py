"""add session web search flag

Revision ID: c4d5e6f7a8b9
Revises: f0c79d17deac
Create Date: 2026-12-07

sessions 增加 ``web_search_enabled``，默认 false。existing sessions 自动关闭；
provider 是否可用在运行时按模型配置与环境变量解析，不在迁移中判断。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4d5e6f7a8b9"
down_revision: str | Sequence[str] | None = "f0c79d17deac"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "sessions",
        sa.Column(
            "web_search_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("sessions", "web_search_enabled")
