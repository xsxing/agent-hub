"""add encrypted refresh tokens for automation resources

Revision ID: b5c6d7e8f9a0
Revises: a4b5c6d7e8f9
Create Date: 2026-12-22

为定时任务 / Webhook / 批量运行增加专属 refresh token 密文，用于 access JWT
过期后的自动刷新。
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b5c6d7e8f9a0"
down_revision: str | Sequence[str] | None = "a4b5c6d7e8f9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("scheduled_tasks", "webhooks", "batch_jobs")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column("encrypted_refresh_token", sa.Text(), nullable=True),
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_column(table, "encrypted_refresh_token")
