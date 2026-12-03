"""add user assets

Revision ID: f0c79d17deac
Revises: b2c3d4e5f6a7
Create Date: 2026-12-03 21:53:09.632156

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f0c79d17deac'
down_revision: Union[str, Sequence[str], None] = 'b2c3d4e5f6a7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """用户图片资产：按用户隔离的 PNG/JPEG/WebP/GIF 内容与配额统计。"""
    op.create_table(
        "user_assets",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("mime", sa.Text(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_assets_user", "user_assets", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_user_assets_user", table_name="user_assets")
    op.drop_table("user_assets")
