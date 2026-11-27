"""add model_options to model_configs

Revision ID: e8f2a6c4b9d1
Revises: a7f3c2d91e54
Create Date: 2026-11-27
"""

import sqlalchemy as sa
from alembic import op

revision = "e8f2a6c4b9d1"
down_revision = "a7f3c2d91e54"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_configs", sa.Column("model_options", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("model_configs", "model_options")
