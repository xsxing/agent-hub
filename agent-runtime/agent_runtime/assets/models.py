"""用户图片资产的 ORM 模型。

图片内容以 ``LargeBinary`` 存在 ``user_assets.content``，按用户隔离；表结构由
Alembic 管理（``agent-runtime/agent_runtime/alembic/versions/``）。
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import DateTime, Index, Integer, LargeBinary, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import Base


class UserAsset(Base):
    """一个用户上传的图片资产。"""

    __tablename__ = "user_assets"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    mime: Mapped[str] = mapped_column(Text, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (Index("ix_user_assets_user", "user_id"),)
