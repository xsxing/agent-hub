"""租户 token 用量配额与账本服务。

- 配额按用户归属（跨工作区累计），日/月周期按 UTC 自然边界切分；
- 用户级配置优先于全局默认（user_id IS NULL）；
- 仅统计 token（prompt + completion），不估算费用。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import LlmUsage, UsageQuota

PERIODS = ("daily", "monthly")
GROUP_BY_FIELDS = ("user", "workspace", "agent", "model")

_DIMENSION_LABELS = {
    "daily_tokens": "今日 token",
    "monthly_tokens": "本月 token",
}


def _utc_now(now: dt.datetime | None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=dt.UTC)
    return now.astimezone(dt.UTC)


def period_bounds(now: dt.datetime | None = None) -> dict[str, tuple[dt.datetime, dt.datetime]]:
    """返回 UTC 自然日与自然月的 [start, end) 边界。"""
    current = _utc_now(now)
    day_start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + dt.timedelta(days=1)
    month_start = day_start.replace(day=1)
    if month_start.month == 12:
        month_end = month_start.replace(year=month_start.year + 1, month=1)
    else:
        month_end = month_start.replace(month=month_start.month + 1)
    return {
        "daily": (day_start, day_end),
        "monthly": (month_start, month_end),
    }


@dataclass
class UsageSnapshot:
    daily_tokens_used: int = 0
    monthly_tokens_used: int = 0
    daily_token_limit: int | None = None
    monthly_token_limit: int | None = None


class QuotaExceeded(Exception):
    """用户用量达到配额上限。"""

    def __init__(
        self,
        *,
        dimension: str,
        limit: int | float,
        used: int | float,
        resets_at: dt.datetime,
    ) -> None:
        self.dimension = dimension
        self.limit = limit
        self.used = used
        self.resets_at = resets_at
        label = _DIMENSION_LABELS.get(dimension, dimension)
        super().__init__(
            f"已达到{label}配额上限（已用 {used} / 上限 {limit}），"
            f"将于 {resets_at.isoformat()} 重置"
        )


async def _limit_for(session: AsyncSession, user_id: int, period: str) -> int | None:
    row = await session.scalar(
        select(UsageQuota)
        .where(UsageQuota.user_id == user_id, UsageQuota.period == period)
        .limit(1)
    )
    if row is None:
        row = await session.scalar(
            select(UsageQuota)
            .where(UsageQuota.user_id.is_(None), UsageQuota.period == period)
            .limit(1)
        )
    return None if row is None else row.token_limit


async def _usage_sum(
    session: AsyncSession, user_id: int, start: dt.datetime, end: dt.datetime
) -> int:
    row = await session.execute(
        select(
            func.coalesce(func.sum(LlmUsage.prompt_tokens + LlmUsage.completion_tokens), 0),
        ).where(
            LlmUsage.user_id == user_id,
            LlmUsage.created_at >= start,
            LlmUsage.created_at < end,
        )
    )
    tokens = row.scalar_one()
    return int(tokens or 0)


async def load_quota_snapshot(
    session: AsyncSession, user_id: int, now: dt.datetime | None = None
) -> UsageSnapshot:
    """读取用户当前周期 token 用量与生效上限（用户覆盖优先于全局默认）。"""
    current = _utc_now(now)
    bounds = period_bounds(current)
    daily_limit = await _limit_for(session, user_id, "daily")
    monthly_limit = await _limit_for(session, user_id, "monthly")
    daily_tokens = await _usage_sum(session, user_id, *bounds["daily"])
    monthly_tokens = await _usage_sum(session, user_id, *bounds["monthly"])
    return UsageSnapshot(
        daily_tokens_used=daily_tokens,
        monthly_tokens_used=monthly_tokens,
        daily_token_limit=daily_limit,
        monthly_token_limit=monthly_limit,
    )


async def enforce_quota(
    session: AsyncSession, user_id: int, now: dt.datetime | None = None
) -> UsageSnapshot:
    """任一周期 token 用量达到上限即抛 QuotaExceeded。"""
    current = _utc_now(now)
    bounds = period_bounds(current)
    snap = await load_quota_snapshot(session, user_id, now=current)
    checks = (
        ("daily_tokens", snap.daily_token_limit, snap.daily_tokens_used, bounds["daily"][1]),
        (
            "monthly_tokens",
            snap.monthly_token_limit,
            snap.monthly_tokens_used,
            bounds["monthly"][1],
        ),
    )
    for dimension, limit, used, resets_at in checks:
        if limit is not None and used >= limit:
            raise QuotaExceeded(dimension=dimension, limit=limit, used=used, resets_at=resets_at)
    return snap


async def record_usage(
    session: AsyncSession,
    *,
    user_id: int,
    workspace_id: str,
    session_id: str,
    run_id: str,
    agent: str,
    rows: list[dict[str, Any]],
    now: dt.datetime | None = None,
    replace_run: bool = True,
) -> list[LlmUsage]:
    """按模型写入用量账本；空 rows 直接返回。

    ``replace_run=True`` 时先清除同一 run_id 的旧行（暂停/恢复写入累计值，
    保持幂等）；异常/取消路径用 ``False`` 追加恢复后的增量行，避免覆盖暂停前用量。
    """
    if not rows:
        return []
    created_at = _utc_now(now)
    records: list[LlmUsage] = []
    for item in rows:
        provider = str(item.get("provider") or "unknown")
        model = str(item.get("model") or "unknown")
        prompt_tokens = int(item.get("prompt_tokens") or 0)
        completion_tokens = int(item.get("completion_tokens") or 0)
        cached_tokens = int(item.get("cached_tokens") or 0)
        records.append(
            LlmUsage(
                user_id=user_id,
                workspace_id=workspace_id,
                session_id=session_id,
                run_id=run_id,
                agent=agent,
                provider=provider,
                model=model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cached_tokens=cached_tokens,
                created_at=created_at,
            )
        )
    # 同一 run 可能因审批暂停/恢复多次落账（每次携带累计值），先清除旧行保证幂等。
    if replace_run:
        await session.execute(delete(LlmUsage).where(LlmUsage.run_id == run_id))
    session.add_all(records)
    await session.commit()
    return records


async def set_quota(
    session: AsyncSession,
    user_id: int | None,
    period: str,
    token_limit: int | None,
) -> UsageQuota:
    """新增或更新 token 配额；user_id=None 表示全局默认。"""
    if period not in PERIODS:
        raise ValueError("period 只能是 daily 或 monthly")
    if token_limit is not None and token_limit < 0:
        raise ValueError("token_limit 不能为负数")
    condition = UsageQuota.user_id.is_(None) if user_id is None else UsageQuota.user_id == user_id
    row = await session.scalar(
        select(UsageQuota).where(condition, UsageQuota.period == period).limit(1)
    )
    if row is None:
        row = UsageQuota(user_id=user_id, period=period)
    row.token_limit = token_limit
    row.updated_at = dt.datetime.now(dt.UTC)
    session.add(row)
    await session.commit()
    return row


async def list_quotas(session: AsyncSession) -> list[dict[str, Any]]:
    rows = (await session.scalars(select(UsageQuota).order_by(UsageQuota.id))).all()
    return [
        {
            "user_id": row.user_id,
            "period": row.period,
            "token_limit": row.token_limit,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }
        for row in rows
    ]


async def usage_summary(
    session: AsyncSession,
    *,
    start: dt.datetime,
    end: dt.datetime,
    group_by: str,
) -> list[dict[str, Any]]:
    """按 user/workspace/agent/model 聚合区间内 token 用量。"""
    if group_by not in GROUP_BY_FIELDS:
        raise ValueError("group_by 只能是 user/workspace/agent/model")
    column = {
        "user": LlmUsage.user_id,
        "workspace": LlmUsage.workspace_id,
        "agent": LlmUsage.agent,
        "model": LlmUsage.model,
    }[group_by]
    rows = await session.execute(
        select(
            column.label("group"),
            func.coalesce(func.sum(LlmUsage.prompt_tokens), 0),
            func.coalesce(func.sum(LlmUsage.completion_tokens), 0),
            func.count(LlmUsage.id),
        )
        .where(LlmUsage.created_at >= start, LlmUsage.created_at < end)
        .group_by(column)
        .order_by(column)
    )
    return [
        {
            "group": group,
            "prompt_tokens": int(prompt_tokens or 0),
            "completion_tokens": int(completion_tokens or 0),
            "calls": int(calls or 0),
        }
        for group, prompt_tokens, completion_tokens, calls in rows.all()
    ]
