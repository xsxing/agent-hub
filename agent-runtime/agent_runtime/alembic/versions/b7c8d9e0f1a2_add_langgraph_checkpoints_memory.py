"""add langgraph checkpoints, approvals, memory settings, summaries

Revision ID: b7c8d9e0f1a2
Revises: f6a7b8c9d0e1
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b7c8d9e0f1a2"
down_revision: str | None = "f6a7b8c9d0e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("langgraph_thread_id", sa.Text(), nullable=True))
    # 会话级扩展事件（checkpoint/压缩）不一定绑定 run
    op.alter_column(
        "agent_events",
        "run_id",
        existing_type=sa.Text(),
        nullable=True,
    )

    op.create_table(
        "agent_checkpoints",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "session_id",
            sa.Text(),
            sa.ForeignKey("sessions.session_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_id", sa.Text(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("message_id", sa.BigInteger(), nullable=True),
        sa.Column("event_id", sa.BigInteger(), nullable=True),
        sa.Column("langgraph_thread_id", sa.Text(), nullable=True),
        sa.Column("langgraph_checkpoint_id", sa.Text(), nullable=True),
        sa.Column(
            "state",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_agent_checkpoints_session_created",
        "agent_checkpoints",
        ["session_id", "created_at"],
    )

    op.create_table(
        "agent_approvals",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "session_id",
            sa.Text(),
            sa.ForeignKey("sessions.session_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("agent", sa.Text(), nullable=False),
        sa.Column("langgraph_thread_id", sa.Text(), nullable=True),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column(
            "arguments",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.Integer(), nullable=True),
    )
    op.create_index(
        "ix_agent_approvals_session_status",
        "agent_approvals",
        ["session_id", "status"],
    )
    op.create_index("ix_agent_approvals_run_id", "agent_approvals", ["run_id"])

    op.create_table(
        "agent_memory_settings",
        sa.Column("user_id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.create_table(
        "session_summaries",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "session_id",
            sa.Text(),
            sa.ForeignKey("sessions.session_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("sections", postgresql.JSONB(), nullable=True),
        sa.Column("covered_until_message_id", sa.BigInteger(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "uq_session_summaries_active_session",
        "session_summaries",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("active"),
    )
    op.create_index(
        "ix_session_summaries_session_version",
        "session_summaries",
        ["session_id", "version"],
    )


def downgrade() -> None:
    op.drop_index("ix_session_summaries_session_version", table_name="session_summaries")
    op.drop_index("uq_session_summaries_active_session", table_name="session_summaries")
    op.drop_table("session_summaries")

    op.drop_table("agent_memory_settings")

    op.drop_index("ix_agent_approvals_run_id", table_name="agent_approvals")
    op.drop_index("ix_agent_approvals_session_status", table_name="agent_approvals")
    op.drop_table("agent_approvals")

    op.drop_index("ix_agent_checkpoints_session_created", table_name="agent_checkpoints")
    op.drop_table("agent_checkpoints")

    op.execute("DELETE FROM agent_events WHERE run_id IS NULL")
    op.alter_column(
        "agent_events",
        "run_id",
        existing_type=sa.Text(),
        nullable=False,
    )
    op.drop_column("sessions", "langgraph_thread_id")
