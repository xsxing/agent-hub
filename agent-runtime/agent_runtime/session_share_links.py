"""会话只读分享链接：创建、列表（脱敏）、撤销与公开 transcript。

安全约定：

- 令牌为 ``secrets.token_urlsafe(32)``，只在创建响应返回一次；库中仅存
  SHA-256 哈希，查询时按哈希定位再用 ``hmac.compare_digest`` 校验；
- 链接是持有者能力（bearer capability）：创建时由 editor+ 校验权限，
  之后工作区成员变化不自动吊销（文档已注明）；可通过撤销、过期或删除父
  会话（FK CASCADE）失效；
- 公开 transcript 只包含 user/assistant 消息的 role/content/created_at 与
  引用来源；不包含 reasoning、工具消息、工具参数、审批细节、事件、指标、
  工作区/用户/消息 id，所有文本复用脱敏与危险控制字符清理。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .citations import attach_citations, load_citation_batches
from .models import ChatSession, Message, SessionShareLink
from .session_text import fallback_session_title, sanitize_plain_text

SHARE_TOKEN_BYTES = 32
MAX_EXPIRES_IN_HOURS = 720
MAX_TOKEN_LENGTH = 512


class ShareLinkError(ValueError):
    """分享链接输入非法；``code`` 供路由映射为 400。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def generate_token() -> str:
    return secrets.token_urlsafe(SHARE_TOKEN_BYTES)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def validate_expires_in_hours(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ShareLinkError(
            "invalid_request", f"expires_in_hours 必须是 1..{MAX_EXPIRES_IN_HOURS} 的整数或 null"
        )
    if not 1 <= value <= MAX_EXPIRES_IN_HOURS:
        raise ShareLinkError(
            "invalid_request", f"expires_in_hours 必须在 1..{MAX_EXPIRES_IN_HOURS} 之间"
        )
    return value


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _is_expired(row: SessionShareLink, now: dt.datetime) -> bool:
    return row.expires_at is not None and row.expires_at <= now


def share_link_payload(
    row: SessionShareLink,
    *,
    now: dt.datetime | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    """脱敏视图；仅创建响应可额外附带一次性明文 token 与 URL 路径。"""
    current = now or dt.datetime.now(dt.UTC)
    payload: dict[str, Any] = {
        "id": row.id,
        "session_id": row.session_id,
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
        "expires_at": _iso(row.expires_at),
        "revoked_at": _iso(row.revoked_at),
        "active": row.revoked_at is None and not _is_expired(row, current),
    }
    if token is not None:
        payload["token"] = token
        payload["url"] = f"/shared/{token}"
    return payload


async def create_share_link(
    session: AsyncSession,
    *,
    session_id: str,
    created_by: int,
    expires_in_hours: Any = None,
    now: dt.datetime | None = None,
) -> tuple[SessionShareLink, str]:
    hours = validate_expires_in_hours(expires_in_hours)
    current = now or dt.datetime.now(dt.UTC)
    token = generate_token()
    row = SessionShareLink(
        session_id=session_id,
        created_by=created_by,
        token_hash=hash_token(token),
        expires_at=(current + dt.timedelta(hours=hours)) if hours is not None else None,
        created_at=current,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row, token


async def list_share_links(
    session: AsyncSession,
    session_id: str,
    *,
    include_revoked: bool = False,
) -> list[SessionShareLink]:
    stmt = select(SessionShareLink).where(SessionShareLink.session_id == session_id)
    if not include_revoked:
        stmt = stmt.where(SessionShareLink.revoked_at.is_(None))
    stmt = stmt.order_by(SessionShareLink.created_at.desc(), SessionShareLink.id.desc())
    return list((await session.scalars(stmt)).all())


async def revoke_share_link(
    session: AsyncSession,
    *,
    session_id: str,
    link_id: int,
    now: dt.datetime | None = None,
) -> SessionShareLink | None:
    row = await session.scalar(
        select(SessionShareLink).where(
            SessionShareLink.id == link_id,
            SessionShareLink.session_id == session_id,
        )
    )
    if row is None:
        return None
    if row.revoked_at is None:
        row.revoked_at = now or dt.datetime.now(dt.UTC)
        await session.commit()
        await session.refresh(row)
    return row


async def resolve_share_token(
    session: AsyncSession,
    token: str,
    *,
    now: dt.datetime | None = None,
) -> tuple[SessionShareLink, ChatSession] | None:
    """按令牌哈希查找并校验状态；任何无效/撤销/过期/父会话缺失都返回 None。"""
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        return None
    digest = hash_token(token)
    row = await session.scalar(
        select(SessionShareLink).where(SessionShareLink.token_hash == digest)
    )
    if row is None or not hmac.compare_digest(row.token_hash, digest):
        return None
    current = now or dt.datetime.now(dt.UTC)
    if row.revoked_at is not None or _is_expired(row, current):
        return None
    chat_row = await session.get(ChatSession, row.session_id)
    if chat_row is None:
        return None
    return row, chat_row


async def build_public_transcript(
    session: AsyncSession,
    *,
    chat_row: ChatSession,
    link: SessionShareLink,
) -> dict[str, Any]:
    """构建公开只读 transcript（字段最小化 + 脱敏）。"""
    rows = (
        await session.scalars(
            select(Message)
            .where(
                Message.session_id == chat_row.session_id,
                Message.role.in_(("user", "assistant")),
            )
            .order_by(Message.id)
        )
    ).all()
    message_dicts = [row.as_dict() for row in rows]
    batches = await load_citation_batches(session, chat_row.session_id)
    citations_map = attach_citations(message_dicts, batches)

    first_user = next(
        (row.get("content") for row in message_dicts if row.get("role") == "user"),
        None,
    )
    stored_title = sanitize_plain_text(chat_row.title, max_chars=200).strip()
    title = (
        stored_title
        or sanitize_plain_text(fallback_session_title(first_user), max_chars=200).strip()
    )

    messages: list[dict[str, Any]] = []
    for row in message_dicts:
        item: dict[str, Any] = {
            "role": row["role"],
            "content": sanitize_plain_text(row.get("content")),
            "created_at": _iso(row.get("created_at")),
        }
        if row["role"] == "assistant":
            citations = citations_map.get(row["id"])
            if citations:
                item["citations"] = citations
        messages.append(item)
    return {
        "session": {
            "title": title,
            "agent": chat_row.kind,
            "created_at": _iso(chat_row.created_at),
            "updated_at": _iso(chat_row.updated_at),
        },
        # 兼容直接读取顶层字段的调用方；与 session 内字段一致。
        "title": title,
        "agent": chat_row.kind,
        "created_at": _iso(chat_row.created_at),
        "updated_at": _iso(chat_row.updated_at),
        "expires_at": _iso(link.expires_at),
        "messages": messages,
    }
