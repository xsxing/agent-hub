"""add session_share_links

Revision ID: f2b3c4d5e6a7
Revises: f2a3b4c5d6e7
Create Date: 2026-12-22

变更 K：会话只读分享链接。只存令牌 SHA-256 哈希；父会话删除级联删除。
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f2b3c4d5e6a7"
down_revision: str | Sequence[str] | None = "f2a3b4c5d6e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "session_share_links",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["sessions.session_id"],
            name="fk_session_share_links_session_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("token_hash", name="uq_session_share_links_token_hash"),
    )
    op.create_index(
        "ix_session_share_links_session_id",
        "session_share_links",
        ["session_id"],
    )
    op.create_index(
        "ix_session_share_links_created_by",
        "session_share_links",
        ["created_by"],
    )


def downgrade() -> None:
    op.drop_index("ix_session_share_links_created_by", table_name="session_share_links")
    op.drop_index("ix_session_share_links_session_id", table_name="session_share_links")
    op.drop_table("session_share_links")
