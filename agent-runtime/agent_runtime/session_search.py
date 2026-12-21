"""会话搜索：在用户可访问的工作区会话中匹配标题或消息内容。

访问范围与工作区治理一致：自己拥有的工作区 + 作为成员加入的共享工作区
（viewer / editor / owner 均可搜索）；admin 不因角色获得隐式会话访问。
匹配使用大小写不敏感的 ``ILIKE`` 并对 ``%`` / ``_`` / ``\\`` 做字面转义，
不依赖额外全文索引扩展。排序规则：标题命中优先，其次按会话最近更新时间
倒序；``match_count`` = 命中消息条数 + 标题命中（1）。查询参数为空或超过
上限返回 400 ``invalid_query``。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import ChatSession, Message, Workspace, WorkspaceMember
from .session_text import fallback_session_title, make_snippet, sanitize_plain_text
from .workspaces.permissions import ROLE_RANK

MAX_QUERY_LENGTH = 200
DEFAULT_LIMIT = 20
MAX_LIMIT = 50


class SessionSearchError(ValueError):
    """搜索参数非法；``code`` 供路由层映射为错误响应。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def normalize_query(raw: Any) -> str:
    if not isinstance(raw, str):
        raise SessionSearchError("invalid_query", "q 必须是字符串")
    query = raw.strip()
    if not query:
        raise SessionSearchError("invalid_query", "q 不能为空")
    if len(query) > MAX_QUERY_LENGTH:
        raise SessionSearchError("invalid_query", f"q 不能超过 {MAX_QUERY_LENGTH} 个字符")
    return query


def validate_pagination(limit: Any, offset: Any) -> tuple[int, int]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise SessionSearchError("invalid_request", f"limit 必须在 1..{MAX_LIMIT} 之间")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise SessionSearchError("invalid_request", "offset 必须是非负整数")
    return limit, offset


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like_pattern(query: str) -> str:
    return f"%{_escape_like(query)}%"


async def search_sessions(
    session: AsyncSession,
    *,
    user_id: int,
    query: Any,
    workspace_id: str | None = None,
    agent: str | None = None,
    start: dt.datetime | None = None,
    end: dt.datetime | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """搜索当前用户可访问的会话并返回分页结果。"""
    q = normalize_query(query)
    limit, offset = validate_pagination(limit, offset)
    pattern = _like_pattern(q)

    member_exists = (
        select(WorkspaceMember.workspace_id)
        .where(
            WorkspaceMember.workspace_id == Workspace.id,
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.role.in_(tuple(ROLE_RANK)),
        )
        .exists()
    )
    workspace_join = ChatSession.workspace_id == Workspace.id
    title_match = ChatSession.title.ilike(pattern, escape="\\")
    message_match = (
        select(Message.id)
        .where(
            Message.session_id == ChatSession.session_id,
            Message.content.ilike(pattern, escape="\\"),
        )
        .exists()
    )
    conditions: list[Any] = [
        or_(Workspace.user_id == user_id, member_exists),
        or_(title_match, message_match),
    ]
    if workspace_id:
        conditions.append(ChatSession.workspace_id == workspace_id)
    if agent:
        conditions.append(ChatSession.kind == agent)
    if start is not None:
        conditions.append(ChatSession.updated_at >= start)
    if end is not None:
        conditions.append(ChatSession.updated_at < end)

    total = int(
        await session.scalar(
            select(func.count())
            .select_from(ChatSession)
            .join(Workspace, workspace_join)
            .where(*conditions)
        )
        or 0
    )
    rows = (
        await session.execute(
            select(ChatSession, title_match.label("title_matched"))
            .join(Workspace, workspace_join)
            .where(*conditions)
            .order_by(
                case((title_match, 0), else_=1),
                ChatSession.updated_at.desc(),
                ChatSession.session_id.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
    ).all()

    ids = [row[0].session_id for row in rows]
    matching_messages: dict[str, list[str]] = {sid: [] for sid in ids}
    first_user: dict[str, str] = {}
    if ids:
        message_rows = await session.execute(
            select(Message.session_id, Message.content)
            .where(
                Message.session_id.in_(ids),
                Message.content.ilike(pattern, escape="\\"),
            )
            .order_by(Message.id)
        )
        for session_id, content in message_rows.all():
            matching_messages.setdefault(session_id, []).append(content)

        ranked = (
            select(
                Message.session_id.label("session_id"),
                Message.content.label("content"),
                func.row_number()
                .over(partition_by=Message.session_id, order_by=Message.id)
                .label("rn"),
            )
            .where(Message.session_id.in_(ids), Message.role == "user")
            .subquery()
        )
        first_user = {
            session_id: content
            for session_id, content in (
                await session.execute(
                    select(ranked.c.session_id, ranked.c.content).where(ranked.c.rn == 1)
                )
            ).all()
        }

    items: list[dict[str, Any]] = []
    for session_row, title_matched in rows:
        sid = session_row.session_id
        matches = matching_messages.get(sid, [])
        stored_title = sanitize_plain_text(session_row.title, max_chars=200).strip()
        title = (
            stored_title
            or sanitize_plain_text(
                fallback_session_title(first_user.get(sid)), max_chars=200
            ).strip()
        )
        title_hit = bool(title_matched)
        match_count = len(matches) + (1 if title_hit else 0)
        if matches:
            snippet = make_snippet(matches[0], q)
        else:
            snippet = make_snippet(title, q)
        items.append(
            {
                "session_id": sid,
                "agent": session_row.kind,
                "workspace_id": session_row.workspace_id,
                "title": title,
                "snippet": snippet,
                "match_count": match_count,
                "updated_at": session_row.updated_at.isoformat(),
            }
        )
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "query": q,
    }
