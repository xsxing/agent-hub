"""add session model overrides

Revision ID: b8e4d5f20c61
Revises: a9b401dba6a7
Create Date: 2026-11-27
"""

import sqlalchemy as sa
from alembic import op

revision = "b8e4d5f20c61"
down_revision = "a9b401dba6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("model_override", sa.Text(), nullable=True))
    op.add_column("sessions", sa.Column("effort_override", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("sessions", "effort_override")
    op.drop_column("sessions", "model_override")
