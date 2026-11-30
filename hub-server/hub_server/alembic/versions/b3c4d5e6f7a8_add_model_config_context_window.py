"""add context_window to model_configs

Revision ID: b3c4d5e6f7a8
Revises: f9a1b2c3d4e5
Create Date: 2026-11-30

Hub Server 的 Alembic 迁移链独立于 agent-runtime；本迁移只新增可空列，
历史配置保持未配置（agent 使用供应商预设或保守默认窗口）。
"""

import sqlalchemy as sa
from alembic import op

revision = "b3c4d5e6f7a8"
down_revision = "f9a1b2c3d4e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_configs", sa.Column("context_window", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("model_configs", "context_window")
