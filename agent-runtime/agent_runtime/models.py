"""Agent Runtime的 ORM 模型：会话（sessions）与消息（messages）。

表结构由 Alembic 管理（agent-runtime/agent_runtime/alembic/），本模块只声明模型；
时间列都是 TIMESTAMPTZ，数据库端默认 now()（连接时区固定为 UTC）。
"""

import datetime as dt
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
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

from .extensions import Base


class Workspace(Base):
    """用户可见的一级工作区；每个用户恰好有一个不可删除的默认工作区。

    ``(user_id, name)`` 唯一；部分唯一索引 ``uq_workspaces_default_per_user``
    保证每个用户最多一个 ``is_default`` 行。名称不是身份，默认工作区可重命名。
    """

    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_workspaces_user_name"),
        # 部分唯一索引：每用户最多一个默认工作区（并发创建靠 ON CONFLICT 兜底）
        Index(
            "uq_workspaces_default_per_user",
            "user_id",
            unique=True,
            postgresql_where=text("is_default"),
        ),
    )


class ChatSession(Base):
    """一次对话会话（聊天或简历），按 session_id（uuid4）标识。"""

    __tablename__ = "sessions"

    session_id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)  # "chat" / "resume"
    # 会话强制归属工作区；删除工作区时级联删除会话
    workspace_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 当前活动的 LangGraph thread；回退 fork 后更新
    langgraph_thread_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 会话级模型覆盖（None = 用全局配置）；只覆盖 model 与思考等级
    model_override: Mapped[str | None] = mapped_column(Text, nullable=True)
    effort_override: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 会话级联网搜索开关；默认关闭，provider 可用性在运行时判断
    web_search_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    # 会话级搜索源覆盖：None = 跟随全局 auto；deepseek / tavily = 强制该 provider
    web_search_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    # AI 生成或用户手动设置的会话标题；None 时读取侧回退到首条用户消息
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # 由消息写入时刷新，供工作区会话列表按最近活动排序
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (Index("ix_sessions_workspace_updated", "workspace_id", "updated_at"),)

    def as_dict(self) -> dict:
        """转为普通 dict，供接口/LLM 序列化。"""
        return {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "kind": self.kind,
            "workspace_id": self.workspace_id,
            "model_override": self.model_override,
            "effort_override": self.effort_override,
            "web_search_enabled": self.web_search_enabled,
            "web_search_provider": self.web_search_provider,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class Message(Base):
    """会话内的一条消息，role 为 user / assistant / tool。"""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # 助手消息的思考内容；旧消息与无思考模型为 NULL。
    reasoning: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 用户消息发送时的本轮技能快照 [{id, name, title}]；旧消息为 NULL，
    # 只用于历史展示，不参与技能绑定或模型上下文。
    skills: Mapped[list[dict] | None] = mapped_column(JSONB, nullable=True)
    # 助手消息该轮的建议动作 [{action, label, message}]；旧消息、用户消息与
    # 非 completed 的助手消息为 NULL，只用于历史恢复，不参与模型上下文。
    suggested_actions: Mapped[list[dict] | None] = mapped_column(JSONB, nullable=True)
    # 用户消息发送时的会话引用快照：扩展为
    # [{session_id, title, messages, chars, tokens, truncated}]；旧消息可能为 NULL
    # 或仅含 session_id/title，只用于历史展示，不参与会话归属或模型上下文。
    session_refs: Mapped[list[dict] | None] = mapped_column(JSONB, nullable=True)
    # 用户消息携带的图片附件元数据 [{asset_id, mime, size, detail}]；旧消息为 NULL。
    # 只保存元数据，不落图片内容/base64；模型输入按需从用户资产表读取。
    image_attachments: Mapped[list[dict] | None] = mapped_column(JSONB, nullable=True)
    # 助手消息的结构化输出（已通过 response_schema 校验的 JSON 值）；未启用/失败为 NULL。
    structured_output: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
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
            "reasoning": self.reasoning,
            "skills": self.skills,
            "suggested_actions": self.suggested_actions,
            "session_refs": self.session_refs,
            "image_attachments": self.image_attachments,
            "structured_output": self.structured_output,
            "created_at": self.created_at,
        }


# ---------------------------------------------------------------------------
# P1 持久化：运行记录、事件流、FileStore 文件（设计与 D6 对应，全部 additive）
# ---------------------------------------------------------------------------


class AgentRun(Base):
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
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    metrics: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    __table_args__ = (
        # 部分唯一索引：只约束 running 状态，终态行可无限累积
        Index(
            "uq_agent_runs_running_session",
            "session_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
        Index("ix_agent_runs_started_at", "started_at"),
    )


class AgentEvent(Base):
    """一条持久化事件；``id`` 全局递增，即会话内的事件顺序。

    ``payload`` 保存 Event.model_dump(mode="json") 的完整结果；令牌、API Key
    与认证请求头由调用方保证不进入事件，本层不做额外落库。
    """

    __tablename__ = "agent_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    # 会话级事件（checkpoint/压缩）可能没有绑定 run，允许为空
    run_id: Mapped[str | None] = mapped_column(
        Text,
        ForeignKey("agent_runs.id", ondelete="CASCADE"),
        nullable=True,
    )
    agent: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        # 回放/分页按 (session_id, id) 升序扫描
        Index("ix_agent_events_session_id_id", "session_id", "id"),
        Index("ix_agent_events_kind_created", "kind", "created_at"),
    )


class AgentFile(Base):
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

    __table_args__ = (UniqueConstraint("session_id", "path", name="uq_agent_files_session_path"),)


# ---------------------------------------------------------------------------
# LangGraph 时代的会话能力：checkpoint、审批、memory 设置、上下文摘要
# ---------------------------------------------------------------------------


class AgentCheckpoint(Base):
    """产品级 checkpoint：映射到 LangGraph thread/checkpoint 与业务快照。"""

    __tablename__ = "agent_checkpoints"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)  # auto / manual
    label: Mapped[str | None] = mapped_column(Text, nullable=True)
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    event_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    langgraph_thread_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    langgraph_checkpoint_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (Index("ix_agent_checkpoints_session_created", "session_id", "created_at"),)


class AgentApproval(Base):
    """一次工具审批；由 LangGraph interrupt 产生，经决策接口恢复。"""

    __tablename__ = "agent_approvals"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    agent: Mapped[str] = mapped_column(Text, nullable=False)
    # 暂停的 LangGraph thread；跨进程恢复审批时使用
    langgraph_thread_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 超时 sweeper 恢复图所需的用户令牌（Fernet 加密，决策/超时后清除）
    encrypted_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool: Mapped[str] = mapped_column(Text, nullable=False)
    arguments: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    decided_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        Index("ix_agent_approvals_session_status", "session_id", "status"),
        Index("ix_agent_approvals_run_id", "run_id"),
        Index("ix_agent_approvals_decided_at", "decided_at"),
    )


class AgentMemorySettings(Base):
    """每用户 memory 总开关；memory 条目本身存在 LangGraph Store。"""

    __tablename__ = "agent_memory_settings"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SessionSummary(Base):
    """会话上下文摘要；每个会话最多一条 active。"""

    __tablename__ = "session_summaries"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    sections: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    covered_until_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index(
            "uq_session_summaries_active_session",
            "session_id",
            unique=True,
            postgresql_where=text("active"),
        ),
        Index("ix_session_summaries_session_version", "session_id", "version"),
    )


# ---------------------------------------------------------------------------
# 用量账本、配额与价格（变更 A）
# ---------------------------------------------------------------------------


class LlmUsage(Base):
    """一次运行中按模型聚合的模型用量；用于配额统计与成本看板。"""

    __tablename__ = "llm_usage"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    workspace_id: Mapped[str] = mapped_column(Text, nullable=False)
    session_id: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    agent: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    completion_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_llm_usage_user_created", "user_id", "created_at"),
        Index("ix_llm_usage_workspace_created", "workspace_id", "created_at"),
        Index("ix_llm_usage_run_id", "run_id"),
        Index("ix_llm_usage_created_at", "created_at"),
    )


class UsageQuota(Base):
    """用户级用量配额；user_id 为 NULL 表示全局默认。"""

    __tablename__ = "usage_quotas"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    period: Mapped[str] = mapped_column(Text, nullable=False)
    token_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "period", name="uq_usage_quotas_user_period"),
        Index(
            "uq_usage_quotas_global_period",
            "period",
            unique=True,
            postgresql_where=text("user_id IS NULL"),
        ),
    )


class MessageFeedback(Base):
    """用户对单条 assistant 消息的反馈；每个用户对同一条消息最多一条。"""

    __tablename__ = "message_feedback"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    message_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("messages.id", ondelete="CASCADE"),
        nullable=False,
    )
    rating: Mapped[str] = mapped_column(Text, nullable=False)  # "up" / "down"
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("message_id", "user_id", name="uq_message_feedback_message_user"),
        Index("ix_message_feedback_user_created", "user_id", "created_at"),
        Index("ix_message_feedback_session_id", "session_id"),
    )


# ---------------------------------------------------------------------------
# 异步与主动执行（变更 F）：定时任务、Webhook、批量运行
# ---------------------------------------------------------------------------


class ScheduledTask(Base):
    """用户定义的定时任务；cron 表达式按 UTC 解释，触发时以创建者令牌运行 agent。"""

    __tablename__ = "scheduled_tasks"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    agent: Mapped[str] = mapped_column(Text, nullable=False)
    workspace_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    cron_expression: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # 创建/更新任务时的用户 JWT（Fernet 加密）；access 过期时用 refresh 自动刷新
    encrypted_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_run_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_run_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_scheduled_tasks_enabled_next_run", "enabled", "next_run_at"),
        Index("ix_scheduled_tasks_user_created", "user_id", "created_at"),
    )


class ScheduledTaskRun(Base):
    """一次定时任务触发记录；run_id 关联实际执行的 agent_runs。"""

    __tablename__ = "scheduled_task_runs"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    task_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("scheduled_tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_scheduled_task_runs_task_created", "task_id", "created_at"),)


class Webhook(Base):
    """入站 Webhook：只保存密钥哈希与前缀，明文仅在创建时返回一次。"""

    __tablename__ = "webhooks"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    agent: Mapped[str] = mapped_column(Text, nullable=False)
    workspace_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    secret_hash: Mapped[str] = mapped_column(Text, nullable=False)
    secret_prefix: Mapped[str] = mapped_column(Text, nullable=False)
    # 创建者 JWT 与专属 refresh token（Fernet 加密）；access 过期自动刷新
    encrypted_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_webhooks_user_created", "user_id", "created_at"),)


class WebhookDelivery(Base):
    """一次 Webhook 触发记录；payload 保存触发时提交的原始消息参数。"""

    __tablename__ = "webhook_deliveries"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    webhook_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("webhooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_webhook_deliveries_webhook_created", "webhook_id", "created_at"),
        Index("ix_webhook_deliveries_status_created", "status", "created_at"),
    )


class BatchJob(Base):
    """一次批量运行请求；由后台 worker 顺序执行其 items。"""

    __tablename__ = "batch_jobs"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    # 创建者 JWT 与专属 refresh token（Fernet 加密），同一批次的 items 共用
    encrypted_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_batch_jobs_user_created", "user_id", "created_at"),)


class BatchItem(Base):
    """批量运行中的一个条目；options 保存除 agent/message/session/workspace 外的消息参数。"""

    __tablename__ = "batch_items"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # uuid4
    batch_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("batch_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    agent: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    session_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    workspace_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True
    )
    options: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_batch_items_batch_position", "batch_id", "position"),
        Index("ix_batch_items_status_created", "status", "created_at"),
    )


# ---------------------------------------------------------------------------
# 治理与多租户基础（变更 E）：工作区成员、服务 API Key、审计日志
# ---------------------------------------------------------------------------


class WorkspaceMember(Base):
    """工作区共享成员；owner 由 ``workspaces.user_id`` 隐式表示，本表只存
    editor / viewer。同一用户在同一工作区最多一行。"""

    __tablename__ = "workspace_members"

    workspace_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    role: Mapped[str] = mapped_column(Text, nullable=False)  # editor / viewer
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_workspace_members_workspace_user"),
        Index("ix_workspace_members_user_id", "user_id"),
    )


class ApiKey(Base):
    """服务 API Key：只存 SHA-256 哈希与掩码前缀；明文仅在创建响应返回一次。

    ``username`` / ``role`` 为创建时的用户快照（API Key 认证不访问 Hub Server）。
    """

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    username: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    key_hash: Mapped[str] = mapped_column(Text, nullable=False)
    prefix: Mapped[str] = mapped_column(Text, nullable=False)  # 明文前 8 位
    scopes: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[\"*\"]'::jsonb")
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_used_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
        Index("ix_api_keys_user_id", "user_id"),
    )


class AuditLog(Base):
    """治理操作审计事件；``detail`` 只存结构化元数据，禁止包含密钥/令牌明文。"""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor_type: Mapped[str] = mapped_column(Text, nullable=False)  # user / api_key / system
    action: Mapped[str] = mapped_column(Text, nullable=False)
    resource_type: Mapped[str] = mapped_column(Text, nullable=False)
    resource_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_audit_logs_created_at", "created_at"),
        Index("ix_audit_logs_user_id", "user_id"),
    )


# ---------------------------------------------------------------------------
# 提示词版本化、发布、A/B 实验与回滚（变更 J）
# ---------------------------------------------------------------------------


class PromptVersion(Base):
    """某个 agent 的一份 system prompt 版本（草稿/已发布/已归档）。

    同一 agent 内版本号唯一；部分唯一索引保证同一 agent 最多一个
    ``published`` 版本。发布新版本会先把旧发布版本置为 ``archived``，
    回滚等价于把历史版本重新发布。
    """

    __tablename__ = "prompt_versions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    agent_name: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="draft")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    label: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("agent_name", "version", name="uq_prompt_versions_agent_version"),
        CheckConstraint(
            "status IN ('draft', 'published', 'archived')",
            name="ck_prompt_versions_status",
        ),
        Index(
            "uq_prompt_versions_published_per_agent",
            "agent_name",
            unique=True,
            postgresql_where=text("status = 'published'"),
        ),
        Index("ix_prompt_versions_agent_status", "agent_name", "status"),
    )


class PromptExperiment(Base):
    """某个 agent 的 A/B 提示词实验：按 session/user 确定性分流到两个版本。

    ``traffic_b_percent`` 为 0..100 的整数百分比（进入变体 B 的流量占比）；
    部分唯一索引保证同一 agent 最多一个 ``active`` 实验。
    """

    __tablename__ = "prompt_experiments"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    agent_name: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    variant_a_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("prompt_versions.id"), nullable=False
    )
    variant_b_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("prompt_versions.id"), nullable=False
    )
    traffic_b_percent: Mapped[int] = mapped_column(Integer, nullable=False, server_default="50")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="draft")
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'active', 'stopped')",
            name="ck_prompt_experiments_status",
        ),
        CheckConstraint(
            "traffic_b_percent >= 0 AND traffic_b_percent <= 100",
            name="ck_prompt_experiments_traffic",
        ),
        Index(
            "uq_prompt_experiments_active_per_agent",
            "agent_name",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index("ix_prompt_experiments_agent_status", "agent_name", "status"),
    )


# ---------------------------------------------------------------------------
# 会话体验（变更 K）：只读分享链接
# ---------------------------------------------------------------------------


class SessionShareLink(Base):
    """会话只读分享链接；只保存令牌的 SHA-256 哈希，明文仅在创建响应返回一次。

    链接是持有者能力（bearer capability）：创建时校验 editor+ 权限，之后不再
    随工作区权限变化重新校验；可通过撤销、过期或删除父会话失效（父会话删除
    由 FK CASCADE 级联删除本表行）。
    """

    __tablename__ = "session_share_links"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    created_by: Mapped[int] = mapped_column(Integer, nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_session_share_links_token_hash"),
        Index("ix_session_share_links_session_id", "session_id"),
        Index("ix_session_share_links_created_by", "created_by"),
    )


class AgentSteering(Base):
    """运行进行中的用户补充要求（插一句）。

    ``status``：pending / applied / withdrawn / unapplied。
    ``applied_step`` 记录生效的模型步骤编号（1 起）。
    """

    __tablename__ = "agent_stearings"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        Text, ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE"), nullable=False
    )
    agent: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'pending'"))
    applied_step: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    applied_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    withdrawn_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_agent_stearings_run_status", "run_id", "status"),
        Index("ix_agent_stearings_session", "session_id"),
    )
