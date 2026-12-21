"""用户反馈服务：消息点赞/点踩、消息历史附带反馈与管理员评测导出。

反馈仅归属于当前用户；upsert 语义（每个用户对同一条消息最多一条）。
导出为 NDJSON 评测用例，schema 与评测回归 harness（变更 C）对齐。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import ChatSession, Message, MessageFeedback

RATINGS = ("up", "down")
MAX_COMMENT_LENGTH = 1000


class FeedbackValidationError(ValueError):
    """反馈输入校验失败（路由层映射为 400）。"""


def normalize_comment(comment: str | None) -> str | None:
    """trim 备注；空字符串存 NULL；超过上限抛 FeedbackValidationError。"""
    if comment is None:
        return None
    trimmed = comment.strip()
    if not trimmed:
        return None
    if len(trimmed) > MAX_COMMENT_LENGTH:
        raise FeedbackValidationError(f"comment 不能超过 {MAX_COMMENT_LENGTH} 字符")
    return trimmed


async def upsert_feedback(
    session: AsyncSession,
    *,
    user_id: int,
    session_id: str,
    message_id: int,
    rating: str,
    comment: str | None,
) -> MessageFeedback:
    """新建或更新当前用户对某条消息的反馈，返回落库后的 ORM 行。"""
    row = await session.scalar(
        select(MessageFeedback).where(
            MessageFeedback.message_id == message_id,
            MessageFeedback.user_id == user_id,
        )
    )
    now = dt.datetime.now(dt.UTC)
    if row is None:
        row = MessageFeedback(
            user_id=user_id,
            session_id=session_id,
            message_id=message_id,
            rating=rating,
            comment=comment,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
    else:
        row.session_id = session_id
        row.rating = rating
        row.comment = comment
        row.updated_at = now
    await session.commit()
    await session.refresh(row)
    return row


async def delete_feedback(
    session: AsyncSession,
    *,
    user_id: int,
    message_id: int,
) -> bool:
    """撤回当前用户对某条消息的反馈；不存在也视为成功（幂等）。"""
    row = await session.scalar(
        select(MessageFeedback).where(
            MessageFeedback.message_id == message_id,
            MessageFeedback.user_id == user_id,
        )
    )
    if row is None:
        return False
    await session.delete(row)
    await session.commit()
    return True


async def feedback_map(
    session: AsyncSession,
    *,
    user_id: int,
    message_ids: list[int],
) -> dict[int, dict[str, Any]]:
    """按消息 id 返回当前用户的反馈摘要，供消息历史接口附带。"""
    if not message_ids:
        return {}
    rows = (
        await session.scalars(
            select(MessageFeedback).where(
                MessageFeedback.user_id == user_id,
                MessageFeedback.message_id.in_(message_ids),
            )
        )
    ).all()
    return {row.message_id: {"rating": row.rating, "comment": row.comment} for row in rows}


async def export_feedback(
    session: AsyncSession,
    *,
    rating: str | None = None,
    start: dt.datetime | None = None,
    end: dt.datetime | None = None,
) -> list[dict[str, Any]]:
    """导出反馈为评测用例 dict 列表，按 (created_at, id) 升序稳定排序。

    ``input.messages`` 截止到被反馈 assistant 消息之前（包含触发它的 user
    消息），被反馈回答文本只放在 ``metadata.bad_answer``；区间为
    ``[start, end)``。
    """
    stmt = (
        select(MessageFeedback, Message.content, ChatSession.kind)
        .join(Message, Message.id == MessageFeedback.message_id)
        .join(ChatSession, ChatSession.session_id == MessageFeedback.session_id)
    )
    if rating is not None:
        stmt = stmt.where(MessageFeedback.rating == rating)
    if start is not None:
        stmt = stmt.where(MessageFeedback.created_at >= start)
    if end is not None:
        stmt = stmt.where(MessageFeedback.created_at < end)
    stmt = stmt.order_by(MessageFeedback.created_at.asc(), MessageFeedback.id.asc())
    rows = (await session.execute(stmt)).all()

    items: list[dict[str, Any]] = []
    for feedback, bad_answer, agent_kind in rows:
        history_rows = (
            await session.scalars(
                select(Message)
                .where(
                    Message.session_id == feedback.session_id,
                    Message.id < feedback.message_id,
                    Message.role.in_(("user", "assistant")),
                )
                .order_by(Message.id.asc())
            )
        ).all()
        items.append(
            {
                "id": f"feedback-{feedback.id}",
                "kind": "agent",
                "agent": agent_kind,
                "input": {
                    "messages": [{"role": row.role, "content": row.content} for row in history_rows]
                },
                "expected": None,
                "metadata": {
                    "source": "feedback",
                    "rating": feedback.rating,
                    "comment": feedback.comment,
                    "session_id": feedback.session_id,
                    "message_id": feedback.message_id,
                    "feedback_id": feedback.id,
                    "created_at": feedback.created_at.isoformat(),
                    "bad_answer": bad_answer,
                },
            }
        )
    return items
