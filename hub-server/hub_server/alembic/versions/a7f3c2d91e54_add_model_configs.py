"""add model_configs

Revision ID: a7f3c2d91e54
Revises: c2a31545bf6e
Create Date: 2026-11-27
"""

import sqlalchemy as sa
from alembic import op

revision = "a7f3c2d91e54"
down_revision = "c2a31545bf6e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_configs",
        sa.Column("id", sa.Integer(), sa.Identity(always=True), primary_key=True),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("api_key_cipher", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("reasoning_effort", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("model_configs")
