"""add message image attachments and structured output

Revision ID: e1a2b3c4d5e6
Revises: f8a9b0c1d2e3
Create Date: 2026-12-22

messages 增加两个可空 JSONB 列：

- ``image_attachments``：用户消息携带的图片附件元数据
  ``[{asset_id, mime, size, detail}]``，只保存元数据，不保存图片内容/base64；
- ``structured_output``：助手消息通过 ``response_schema`` 校验后的 JSON 值。

旧消息两列均为 NULL，不做回填。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "f8a9b0c1d2e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "messages",
        sa.Column(
            "image_attachments", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
    )
    op.add_column(
        "messages",
        sa.Column(
            "structured_output", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
    )


def downgrade() -> None:
    op.drop_column("messages", "structured_output")
    op.drop_column("messages", "image_attachments")
