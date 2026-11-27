"""项目三的 ORM 模型：会话（sessions）与消息（messages）。

表结构由 Alembic 管理（agent/agent/alembic/），本模块只声明模型；
时间列都是 TIMESTAMPTZ，数据库端默认 now()（连接时区固定为 UTC）。
"""

import datetime as dt

from sqlalchemy import DateTime, ForeignKey, Identity, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from .extensions import db


class ChatSession(db.Model):
    """一次对话会话（聊天或简历），按 session_id（uuid4）标识。"""

    __tablename__ = "sessions"

    session_id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)  # "chat" / "resume"
    # 会话级模型覆盖（None = 用全局配置）；只覆盖 model 与思考等级
    model_override: Mapped[str | None] = mapped_column(Text, nullable=True)
    effort_override: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def as_dict(self) -> dict:
        """转为普通 dict，供接口/LLM 序列化。"""
        return {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "kind": self.kind,
            "model_override": self.model_override,
            "effort_override": self.effort_override,
            "created_at": self.created_at,
        }


class Message(db.Model):
    """会话内的一条消息，role 为 user / assistant / tool。"""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(
        Integer, Identity(always=True), primary_key=True
    )
    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def as_dict(self) -> dict:
        """转为普通 dict，供接口/LLM 序列化。"""
        return {
            "id": self.id,
            "session_id": self.session_id,
            "role": self.role,
            "content": self.content,
            "created_at": self.created_at,
        }
