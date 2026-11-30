"""会话摘要的持久化：每会话一条 active，版本递增。"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import SessionSummary
from .summary import normalize_summary, render_summary


async def get_active_summary(session: AsyncSession, session_id: str) -> dict[str, Any] | None:
    row = (
        await session.scalars(
            select(SessionSummary).where(
                SessionSummary.session_id == session_id,
                SessionSummary.active.is_(True),
            )
        )
    ).first()
    if row is None:
        return None
    return {
        "id": row.id,
        "summary": row.summary,
        "sections": row.sections,
        "covered_until_message_id": row.covered_until_message_id,
        "version": row.version,
        "created_at": row.created_at,
    }


async def save_summary(
    session: AsyncSession,
    session_id: str,
    summary: dict[str, Any],
    *,
    covered_until_message_id: int | None = None,
) -> dict[str, Any]:
    """把压缩结果写成新的 active 版本，旧版本置为非 active。"""
    current = await get_active_summary(session, session_id)
    version = (current["version"] if current else 0) + 1
    await session.execute(
        update(SessionSummary)
        .where(SessionSummary.session_id == session_id, SessionSummary.active.is_(True))
        .values(active=False)
    )
    normalized = normalize_summary(summary)
    normalized["version"] = version

    row = SessionSummary(
        id=str(uuid.uuid4()),
        session_id=session_id,
        summary=render_summary(normalized),
        sections=normalized,
        covered_until_message_id=covered_until_message_id,
        version=version,
        active=True,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {
        "id": row.id,
        "summary": row.summary,
        "sections": row.sections,
        "covered_until_message_id": row.covered_until_message_id,
        "version": row.version,
        "created_at": row.created_at,
    }


def context_payload(
    *,
    context_window: int,
    threshold_tokens: int,
    estimated_tokens: int,
    summary: dict[str, Any] | None,
) -> dict[str, Any]:
    ratio = (estimated_tokens / threshold_tokens) if threshold_tokens > 0 else 0.0
    return {
        "context_window": context_window,
        "threshold_tokens": threshold_tokens,
        "estimated_tokens": estimated_tokens,
        "ratio": round(min(ratio, 1.0), 4),
        "summary": summary,
    }
