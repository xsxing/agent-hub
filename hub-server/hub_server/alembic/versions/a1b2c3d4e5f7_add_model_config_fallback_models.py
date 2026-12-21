"""add model_configs.fallback_models

Revision ID: a1b2c3d4e5f7
Revises: 162a9f6ddc9a
Create Date: 2026-12-21

模型配置增加备用模型列表（JSON 数组文本），主模型失败时按顺序 fallback。
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1b2c3d4e5f7"
down_revision: str | Sequence[str] | None = "162a9f6ddc9a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "model_configs",
        sa.Column("fallback_models", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("model_configs", "fallback_models")
