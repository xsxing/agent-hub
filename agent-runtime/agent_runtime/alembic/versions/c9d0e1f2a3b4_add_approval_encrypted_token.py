"""add encrypted approval token

Revision ID: c9d0e1f2a3b4
Revises: b7c8d9e0f1a2
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9d0e1f2a3b4"
down_revision: str | None = "b7c8d9e0f1a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "agent_approvals",
        sa.Column("encrypted_token", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("agent_approvals", "encrypted_token")
