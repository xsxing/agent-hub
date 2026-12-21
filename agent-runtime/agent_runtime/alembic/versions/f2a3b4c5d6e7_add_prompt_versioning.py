"""add prompt_versions and prompt_experiments

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-22

提示词版本化、发布与 A/B 实验：按 agent 保存不可变版本（draft/published/archived）
与实验（draft/active/stopped），部分唯一索引保证每个 agent 最多一个发布版本、
最多一个 active 实验。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f2a3b4c5d6e7"
down_revision: str | Sequence[str] | None = "e1f2a3b4c5d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "prompt_versions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("agent_name", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("system_prompt", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'draft'"), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("agent_name", "version", name="uq_prompt_versions_agent_version"),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'archived')",
            name="ck_prompt_versions_status",
        ),
    )
    op.create_index(
        "uq_prompt_versions_published_per_agent",
        "prompt_versions",
        ["agent_name"],
        unique=True,
        postgresql_where=sa.text("status = 'published'"),
    )
    op.create_index(
        "ix_prompt_versions_agent_status",
        "prompt_versions",
        ["agent_name", "status"],
    )

    op.create_table(
        "prompt_experiments",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("agent_name", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("variant_a_version_id", sa.BigInteger(), nullable=False),
        sa.Column("variant_b_version_id", sa.BigInteger(), nullable=False),
        sa.Column("traffic_b_percent", sa.Integer(), server_default=sa.text("50"), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'draft'"), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["variant_a_version_id"], ["prompt_versions.id"]),
        sa.ForeignKeyConstraint(["variant_b_version_id"], ["prompt_versions.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('draft', 'active', 'stopped')",
            name="ck_prompt_experiments_status",
        ),
        sa.CheckConstraint(
            "traffic_b_percent >= 0 AND traffic_b_percent <= 100",
            name="ck_prompt_experiments_traffic",
        ),
    )
    op.create_index(
        "uq_prompt_experiments_active_per_agent",
        "prompt_experiments",
        ["agent_name"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "ix_prompt_experiments_agent_status",
        "prompt_experiments",
        ["agent_name", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_prompt_experiments_agent_status", table_name="prompt_experiments")
    op.drop_index("uq_prompt_experiments_active_per_agent", table_name="prompt_experiments")
    op.drop_table("prompt_experiments")
    op.drop_index("ix_prompt_versions_agent_status", table_name="prompt_versions")
    op.drop_index("uq_prompt_versions_published_per_agent", table_name="prompt_versions")
    op.drop_table("prompt_versions")
