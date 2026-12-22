"""知识库 ORM：知识库、文档、切块（pgvector 1024 维）、会话-知识库绑定。"""

from __future__ import annotations

import datetime as dt

from pgvector.sqlalchemy import Vector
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

from ..extensions import Base

KB_VECTOR_DIM = 1024


class KnowledgeBase(Base):
    """一个知识库；owner_user_id 为 NULL 表示管理员共享库。"""

    __tablename__ = "knowledge_bases"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    owner_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    visibility: Mapped[str] = mapped_column(Text, nullable=False)  # private / shared
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    embedding_model: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_dim: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_kb_owner", "owner_user_id"),
        Index(
            "uq_kb_private_owner_name",
            "owner_user_id",
            "name",
            unique=True,
            postgresql_where=text("owner_user_id IS NOT NULL"),
        ),
        Index(
            "uq_kb_shared_name",
            "name",
            unique=True,
            postgresql_where=text("owner_user_id IS NULL"),
        ),
    )


class KbDocument(Base):
    """知识库中的原始文档；status: ingesting / ready / failed。"""

    __tablename__ = "kb_documents"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    kb_id: Mapped[str] = mapped_column(
        Text, ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'ingesting'"))
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("kb_id", "checksum", name="uq_kb_documents_kb_checksum"),
        Index("ix_kb_documents_kb", "kb_id"),
    )


class KbChunk(Base):
    """文档切块；embedding 固定 1024 维（BGE-M3 dense 向量）。"""

    __tablename__ = "kb_chunks"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    kb_id: Mapped[str] = mapped_column(
        Text, ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=False
    )
    document_id: Mapped[str] = mapped_column(
        Text, ForeignKey("kb_documents.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False)
    heading_path: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    chunk_metadata: Mapped[dict] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # 全文腿：标题路径 + 正文的 jieba token（空格连接）与写入时的分词器版本
    search_text: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    tokenizer_version: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    embedding: Mapped[list[float]] = mapped_column(Vector(KB_VECTOR_DIM), nullable=False)

    __table_args__ = (
        Index("ix_kb_chunks_kb", "kb_id"),
        Index("ix_kb_chunks_document", "document_id"),
        Index(
            "ix_kb_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index(
            "ix_kb_chunks_search_tsv",
            text("to_tsvector('simple', search_text)"),
            postgresql_using="gin",
        ),
        Index("ix_kb_chunks_tokenizer_version", "tokenizer_version"),
    )


class KbJob(Base):
    """一次异步入库任务；一个文档对应一个任务，重试复用同一行。"""

    __tablename__ = "kb_jobs"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    kb_id: Mapped[str] = mapped_column(
        Text, ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=False
    )
    document_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("kb_documents.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'queued'"))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    progress_current: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    progress_total: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_kb_jobs_status_created", "status", "created_at"),
        Index("ix_kb_jobs_kb_created", "kb_id", "created_at"),
        UniqueConstraint("document_id", name="uq_kb_jobs_document"),
    )


class SessionKnowledgeBase(Base):
    """会话与知识库的绑定；position 保留选择顺序。"""

    __tablename__ = "session_knowledge_bases"

    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    kb_id: Mapped[str] = mapped_column(
        Text, ForeignKey("knowledge_bases.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class KbAnswerWatch(Base):
    """用户对某条回答的「有答案时提醒我」关注。

    每个用户对同一条 assistant 消息最多一个关注；``status`` 为
    pending / notified / cancelled。``checked_document_ids`` 记录已检查过的
    文档，保证同一文档重复处理不重复提醒；``evidence`` 保存命中的依据。
    """

    __tablename__ = "kb_answer_watches"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    kb_id: Mapped[str] = mapped_column(
        Text, ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("messages.id", ondelete="CASCADE"), nullable=False
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'pending'"))
    checked_document_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    evidence: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    notified_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "message_id", name="uq_kb_answer_watch_user_message"),
        Index("ix_kb_answer_watches_kb_status", "kb_id", "status"),
        Index("ix_kb_answer_watches_session", "session_id"),
    )
