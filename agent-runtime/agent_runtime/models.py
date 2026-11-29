"""Agent Runtime的 ORM 模型：会话（sessions）与消息（messages）。

表结构由 Alembic 管理（agent-runtime/agent_runtime/alembic/），本模块只声明模型；
时间列都是 TIMESTAMPTZ，数据库端默认 now()（连接时区固定为 UTC）。
"""

import datetime as dt

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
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


# ---------------------------------------------------------------------------
# P1 持久化：运行记录、事件流、FileStore 文件（设计与 D6 对应，全部 additive）
# ---------------------------------------------------------------------------


class AgentRun(db.Model):
    """一次 agent 运行。

    ``status='running'`` 的行由部分唯一索引
    ``uq_agent_runs_running_session`` 保证每个会话最多一条，从而在数据库层
    实现跨 worker 的单会话互斥。``metrics`` 存 Usage 的 JSON 摘要。
    """

    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    agent: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    started_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    metrics: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    __table_args__ = (
        # 部分唯一索引：只约束 running 状态，终态行可无限累积
        Index(
            "uq_agent_runs_running_session",
            "session_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
    )


class AgentEvent(db.Model):
    """一条持久化事件；``id`` 全局递增，即会话内的事件顺序。

    ``payload`` 保存 Event.model_dump(mode="json") 的完整结果；令牌、API Key
    与认证请求头由调用方保证不进入事件，本层不做额外落库。
    """

    __tablename__ = "agent_events"

    id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("agent_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    agent: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    __table_args__ = (
        # 回放/分页按 (session_id, id) 升序扫描
        Index("ix_agent_events_session_id_id", "session_id", "id"),
    )


class AgentFile(db.Model):
    """数据库版 FileStore 的一个文件；(session_id, path) 唯一，按会话隔离。"""

    __tablename__ = "agent_files"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    path: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    content_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "session_id", "path", name="uq_agent_files_session_path"
        ),
    )
