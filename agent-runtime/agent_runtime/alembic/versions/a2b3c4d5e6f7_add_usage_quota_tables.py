"""add llm_usage, usage_quotas and llm_prices

Revision ID: a2b3c4d5e6f7
Revises: d7e8f9a0b1c2
Create Date: 2026-12-21

模型用量账本、用户级配额与模型单价表。
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a2b3c4d5e6f7"
down_revision: str | Sequence[str] | None = "d7e8f9a0b1c2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "llm_usage",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.Text(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("agent", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cached_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cost_usd", sa.Numeric(14, 6), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_llm_usage_user_created", "llm_usage", ["user_id", "created_at"])
    op.create_index(
        "ix_llm_usage_workspace_created", "llm_usage", ["workspace_id", "created_at"]
    )
    op.create_index("ix_llm_usage_run_id", "llm_usage", ["run_id"])

    op.create_table(
        "usage_quotas",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("period", sa.Text(), nullable=False),
        sa.Column("token_limit", sa.BigInteger(), nullable=True),
        sa.Column("cost_limit_usd", sa.Numeric(14, 6), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "period", name="uq_usage_quotas_user_period"),
    )
    op.create_index(
        "uq_usage_quotas_global_period",
        "usage_quotas",
        ["period"],
        unique=True,
        postgresql_where=sa.text("user_id IS NULL"),
    )

    op.create_table(
        "llm_prices",
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("input_per_1m", sa.Numeric(14, 6), server_default=sa.text("0"), nullable=False),
        sa.Column("output_per_1m", sa.Numeric(14, 6), server_default=sa.text("0"), nullable=False),
        sa.Column("cache_hit_per_1m", sa.Numeric(14, 6), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("provider", "model"),
    )


def downgrade() -> None:
    op.drop_table("llm_prices")
    op.drop_index("uq_usage_quotas_global_period", table_name="usage_quotas")
    op.drop_table("usage_quotas")
    op.drop_index("ix_llm_usage_run_id", table_name="llm_usage")
    op.drop_index("ix_llm_usage_workspace_created", table_name="llm_usage")
    op.drop_index("ix_llm_usage_user_created", table_name="llm_usage")
    op.drop_table("llm_usage")
