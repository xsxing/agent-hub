"""drop resume photo asset

Revision ID: 162a9f6ddc9a
Revises: 652724fde693
Create Date: 2026-12-11 00:14:04.644265

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "162a9f6ddc9a"
down_revision: str | None = "652724fde693"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("resumes", "photo_asset_id")


def downgrade() -> None:
    op.add_column("resumes", sa.Column("photo_asset_id", sa.Text(), nullable=True))
