"""ORM 模型：列与约束与原存储层等价，建表由 Alembic 迁移管理。"""

import datetime as dt

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Identity,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from .extensions import Base


class User(Base):
    """用户：第一个注册的是管理员（见 auth.create_user）。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    username: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(32), server_default="user")
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "role": self.role,
            "created_at": self.created_at,
        }


class RefreshToken(Base):
    """refresh token 只存 SHA-256 哈希，每用一次就轮换。"""

    __tablename__ = "refresh_tokens"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))

    def as_dict(self) -> dict:
        return {
            "token_hash": self.token_hash,
            "user_id": self.user_id,
            "expires_at": self.expires_at,
        }


class Resume(Base):
    """简历：归属用户，(user_id, title) 唯一，同名保存即更新。"""

    __tablename__ = "resumes"

    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    # 简历照片在资产库中的 id；NULL 表示未设置（空字符串清空为 NULL）
    photo_asset_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    __table_args__ = (UniqueConstraint("user_id", "title"),)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "title": self.title,
            "content": self.content,
            "photo_asset_id": self.photo_asset_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class Order(Base):
    """订单：归属用户，普通用户只看得到自己的。"""

    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    amount: Mapped[float] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(String(32), server_default="pending")
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "owner_id": self.owner_id,
            "amount": self.amount,
            "status": self.status,
            "created_at": self.created_at,
        }


class ModelConfig(Base):
    """全局模型配置（单例行，id=1）。api_key 以 Fernet 密文存储。"""

    __tablename__ = "model_configs"

    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    base_url: Mapped[str] = mapped_column(Text, nullable=False)
    api_key_cipher: Mapped[str] = mapped_column(Text, nullable=True)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    reasoning_effort: Mapped[str] = mapped_column(Text, nullable=True)  # low/high/max
    # 模型上下文窗口（token），供 agent 压缩预算使用；空 = 未配置
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 供应商预设 id（deepseek/glm/custom）；历史配置为空时按 base_url 推导
    provider: Mapped[str] = mapped_column(Text, nullable=True)
    # 管理员"测试连接"拉到的模型列表（JSON 文本），供所有登录用户的会话切换控件使用
    model_options: Mapped[str] = mapped_column(Text, nullable=True)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
