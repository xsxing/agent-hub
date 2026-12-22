"""会话与消息存储：history 函数是聊天/简历 agent 读写历史的唯一入口。

会话（sessions 表）与消息（messages 表）存Agent Runtime自己的 PostgreSQL 库
（连接串见环境变量 AGENT_RUNTIME_DATABASE_URL，默认值见
agent_runtime.extensions.DEFAULT_DATABASE_URL）。

写入规则（对所有函数一致）：history 函数自己 ``await session.commit()`` ——
数据落库即对其他连接可见；调用方传入了自定义 session 也不例外，异常时向上抛、
不代为 rollback。

session 参数约定（所有函数相同）：
- 传入 ``AsyncSession`` 时原样使用（请求依赖或测试注入的独立会话）；
- 为 None 时使用当前上下文登记的会话工厂（``async with factory()``）打开一个
  短生命周期会话，函数内自行 commit 后关闭。

时间列（created_at）以 datetime（UTC，带时区）返回；转 ISO 字符串是接口
层的职责（datetime.isoformat() 输出即 ISO 8601）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .extensions import get_session_factory
from .models import ChatSession, Message

# 消息角色（append_message 的合法取值）
ROLES = ("user", "assistant", "tool")


def _kinds() -> tuple[str, ...]:
    """会话种类来自 agent 注册表，新增 agent 不需要改 history。"""
    from .agents import AGENTS

    return tuple(AGENTS)


@asynccontextmanager
async def _session_scope(session: AsyncSession | None) -> AsyncIterator[AsyncSession]:
    """传入会话原样使用；否则从上下文会话工厂打开一个并负责关闭。"""
    if session is not None:
        yield session
        return
    async with get_session_factory()() as owned:
        yield owned


async def create_session(
    user_id: int,
    kind: str,
    workspace_id: str,
    session: AsyncSession | None = None,
    *,
    session_id: str | None = None,
    web_search_enabled: bool = False,
    web_search_provider: str | None = None,
) -> str:
    """新建一个归属工作区的会话，返回 session_id。

    默认生成 uuid4；调用方可传 ``session_id``（草稿会话 id）在首次发送时
    用客户端已上传附件目录对应的 id 建会话，避免提前创建空会话。

    ``workspace_id`` 是必填：每个会话必须恰好属于一个工作区（数据库列为
    NOT NULL + FK）。调用方负责把用户指定的工作区或默认工作区解析成 id。
    """
    kinds = _kinds()
    if kind not in kinds:
        raise ValueError(f"kind 必须是 {kinds} 之一，收到 {kind!r}")
    if not isinstance(workspace_id, str) or not workspace_id:
        raise ValueError("workspace_id 必须是非空字符串")
    if session_id is None:
        session_id = str(uuid.uuid4())
    elif not isinstance(session_id, str) or not session_id:
        raise ValueError("session_id 必须是非空字符串")
    async with _session_scope(session) as db:
        db.add(
            ChatSession(
                session_id=session_id,
                user_id=user_id,
                kind=kind,
                workspace_id=workspace_id,
                web_search_enabled=bool(web_search_enabled),
                web_search_provider=web_search_provider,
            )
        )
        await db.commit()
    return session_id


async def get_session_row(session_id: str, session: AsyncSession | None = None) -> dict | None:
    """按 session_id 查会话；不存在返回 None。

    返回 dict 的键：session_id, user_id, kind, workspace_id, model_override,
    effort_override, title, created_at, updated_at。
    """
    stmt = select(ChatSession).where(ChatSession.session_id == session_id)
    async with _session_scope(session) as db:
        row = (await db.scalars(stmt)).first()
    return row.as_dict() if row is not None else None


async def append_message(
    session_id: str,
    role: str,
    content: str,
    session: AsyncSession | None = None,
    *,
    reasoning: str | None = None,
    skills: list[dict] | None = None,
    suggested_actions: list[dict] | None = None,
    session_refs: list[dict] | None = None,
    image_attachments: list[dict] | None = None,
    structured_output: object | None = None,
) -> None:
    """向会话追加一条消息（role: "user"/"assistant"/"tool"）。

    ``reasoning`` 是助手消息的思考内容（无思考时为 None），只随助手消息写入。
    ``skills`` 是用户消息的本轮技能快照 ``[{id, name, title}]``；不传则写 NULL，
    旧消息与不关心快照的调用方保持兼容。
    ``suggested_actions`` 是 completed 助手消息的建议动作
    ``[{action, label, message}]``；不传或非 completed 的消息写 NULL。
    ``session_refs`` 是用户消息的会话引用快照（扩展为
    ``[{session_id, title, messages, chars, tokens, truncated}]``，兼容旧形状
    ``[{session_id, title}]``）；
    不传则写 NULL，旧消息与不关心快照的调用方保持兼容。
    ``image_attachments`` 是用户消息的图片附件元数据
    ``[{asset_id, mime, size, detail}]``（不存图片内容）；``structured_output``
    是已通过 schema 校验的助手结构化输出；不传均为 NULL。
    同时刷新 ``sessions.updated_at``：工作区会话列表按最近活动排序。
    """
    if role not in ROLES:
        raise ValueError(f"role 必须是 {ROLES} 之一，收到 {role!r}")
    async with _session_scope(session) as db:
        db.add(
            Message(
                session_id=session_id,
                role=role,
                content=content,
                reasoning=reasoning,
                skills=skills,
                suggested_actions=suggested_actions,
                session_refs=session_refs,
                image_attachments=image_attachments,
                structured_output=structured_output,
            )
        )
        await db.execute(
            update(ChatSession)
            .where(ChatSession.session_id == session_id)
            .values(updated_at=func.now())
        )
        await db.commit()


async def list_messages(
    session_id: str, limit: int = 200, session: AsyncSession | None = None
) -> list[dict]:
    """按 id 升序返回会话的最近 limit 条消息。

    先按 id 降序取最新 limit 条，再翻回升序——上下文窗口要的是
    "最近的 N 条，顺序仍按时间先后"。
    """
    stmt = (
        select(Message)
        .where(Message.session_id == session_id)
        .order_by(Message.id.desc())
        .limit(limit)
    )
    async with _session_scope(session) as db:
        rows = (await db.scalars(stmt)).all()
    return [row.as_dict() for row in reversed(rows)]
