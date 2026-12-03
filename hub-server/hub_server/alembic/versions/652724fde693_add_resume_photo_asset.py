"""add resume photo asset

Revision ID: 652724fde693
Revises: b3c4d5e6f7a8
Create Date: 2026-12-03 22:02:35.350811

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '652724fde693'
down_revision: str | None = 'b3c4d5e6f7a8'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("resumes", sa.Column("photo_asset_id", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("resumes", "photo_asset_id")
