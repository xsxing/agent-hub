"""add observability query indexes

Revision ID: d9e0f1a2b3c4
Revises: a2b3c4d5e6f7
Create Date: 2026-12-21

管理看板按时间区间聚合 agent_runs / agent_events / llm_usage /
agent_approvals，补齐时间过滤与事件类型索引。
"""
from collections.abc import Sequence

from alembic import op

revision: str = "d9e0f1a2b3c4"
down_revision: str | Sequence[str] | None = "a2b3c4d5e6f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_agent_runs_started_at", "agent_runs", ["started_at"])
    op.create_index("ix_agent_events_kind_created", "agent_events", ["kind", "created_at"])
    op.create_index("ix_llm_usage_created_at", "llm_usage", ["created_at"])
    op.create_index("ix_agent_approvals_decided_at", "agent_approvals", ["decided_at"])


def downgrade() -> None:
    op.drop_index("ix_agent_approvals_decided_at", table_name="agent_approvals")
    op.drop_index("ix_llm_usage_created_at", table_name="llm_usage")
    op.drop_index("ix_agent_events_kind_created", table_name="agent_events")
    op.drop_index("ix_agent_runs_started_at", table_name="agent_runs")
