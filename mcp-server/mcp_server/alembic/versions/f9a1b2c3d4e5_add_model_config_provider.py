"""add provider to model_configs

Revision ID: f9a1b2c3d4e5
Revises: e8f2a6c4b9d1
Create Date: 2026-11-27
"""

import sqlalchemy as sa
from alembic import op

revision = "f9a1b2c3d4e5"
down_revision = "e8f2a6c4b9d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_configs", sa.Column("provider", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("model_configs", "provider")
