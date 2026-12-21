"""租户用量配额与成本账本服务。

- 配额按用户归属（跨工作区累计），日/月周期按 UTC 自然边界切分；
- 用户级配置优先于全局默认（user_id IS NULL）；
- 价格缺失按 0 计费，仅 token 限额生效；
- 费用计算：prompt_tokens 中 cached_tokens 部分按 cache_hit 单价（未配置
  时按 input 单价），其余按 input 单价，completion 按 output 单价。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import LlmPrice, LlmUsage, UsageQuota

PERIODS = ("daily", "monthly")
GROUP_BY_FIELDS = ("user", "workspace", "agent", "model")

_DIMENSION_LABELS = {
    "daily_tokens": "今日 token",
    "monthly_tokens": "本月 token",
    "daily_cost": "今日费用",
    "monthly_cost": "本月费用",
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
    daily_cost_used: float = 0.0
    monthly_cost_used: float = 0.0
    daily_token_limit: int | None = None
    monthly_token_limit: int | None = None
    daily_cost_limit: float | None = None
    monthly_cost_limit: float | None = None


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


async def _limits_for(
    session: AsyncSession, user_id: int, period: str
) -> tuple[int | None, float | None]:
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
    if row is None:
        return None, None
    cost = float(row.cost_limit_usd) if row.cost_limit_usd is not None else None
    return row.token_limit, cost


async def _usage_sum(
    session: AsyncSession, user_id: int, start: dt.datetime, end: dt.datetime
) -> tuple[int, float]:
    row = await session.execute(
        select(
            func.coalesce(func.sum(LlmUsage.prompt_tokens + LlmUsage.completion_tokens), 0),
            func.coalesce(func.sum(LlmUsage.cost_usd), 0),
        ).where(
            LlmUsage.user_id == user_id,
            LlmUsage.created_at >= start,
            LlmUsage.created_at < end,
        )
    )
    tokens, cost = row.one()
    return int(tokens or 0), float(cost or 0)


async def load_quota_snapshot(
    session: AsyncSession, user_id: int, now: dt.datetime | None = None
) -> UsageSnapshot:
    """读取用户当前周期用量与生效上限（用户覆盖优先于全局默认）。"""
    current = _utc_now(now)
    bounds = period_bounds(current)
    daily_limit, daily_cost_limit = await _limits_for(session, user_id, "daily")
    monthly_limit, monthly_cost_limit = await _limits_for(session, user_id, "monthly")
    daily_tokens, daily_cost = await _usage_sum(session, user_id, *bounds["daily"])
    monthly_tokens, monthly_cost = await _usage_sum(session, user_id, *bounds["monthly"])
    return UsageSnapshot(
        daily_tokens_used=daily_tokens,
        monthly_tokens_used=monthly_tokens,
        daily_cost_used=daily_cost,
        monthly_cost_used=monthly_cost,
        daily_token_limit=daily_limit,
        monthly_token_limit=monthly_limit,
        daily_cost_limit=daily_cost_limit,
        monthly_cost_limit=monthly_cost_limit,
    )


async def enforce_quota(
    session: AsyncSession, user_id: int, now: dt.datetime | None = None
) -> UsageSnapshot:
    """任一周期用量达到上限即抛 QuotaExceeded。"""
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
        ("daily_cost", snap.daily_cost_limit, snap.daily_cost_used, bounds["daily"][1]),
        ("monthly_cost", snap.monthly_cost_limit, snap.monthly_cost_used, bounds["monthly"][1]),
    )
    for dimension, limit, used, resets_at in checks:
        if limit is not None and used >= limit:
            raise QuotaExceeded(dimension=dimension, limit=limit, used=used, resets_at=resets_at)
    return snap


def compute_cost(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    cached_tokens: int,
    input_per_1m: float,
    output_per_1m: float,
    cache_hit_per_1m: float | None,
) -> Decimal:
    """按每百万 token 单价计算费用（保留 6 位小数）。"""
    cached = max(0, min(int(cached_tokens or 0), int(prompt_tokens or 0)))
    uncached = max(0, int(prompt_tokens or 0) - cached)
    cache_price = input_per_1m if cache_hit_per_1m is None else cache_hit_per_1m
    cost = (
        uncached * input_per_1m + cached * cache_price + int(completion_tokens or 0) * output_per_1m
    ) / 1_000_000
    return Decimal(str(cost)).quantize(Decimal("0.000001"))


async def load_price_map(
    session: AsyncSession,
) -> dict[tuple[str, str], tuple[float, float, float | None]]:
    """返回 {(provider, model): (input, output, cache_hit)} 映射。"""
    rows = (await session.scalars(select(LlmPrice))).all()
    return {
        (row.provider, row.model): (
            float(row.input_per_1m),
            float(row.output_per_1m),
            float(row.cache_hit_per_1m) if row.cache_hit_per_1m is not None else None,
        )
        for row in rows
    }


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
    """按模型写入用量账本并计算费用；空 rows 直接返回。

    ``replace_run=True`` 时先清除同一 run_id 的旧行（暂停/恢复写入累计值，
    保持幂等）；异常/取消路径用 ``False`` 追加恢复后的增量行，避免覆盖暂停前用量。
    """
    if not rows:
        return []
    created_at = _utc_now(now)
    prices = await load_price_map(session)
    records: list[LlmUsage] = []
    for item in rows:
        provider = str(item.get("provider") or "unknown")
        model = str(item.get("model") or "unknown")
        prompt_tokens = int(item.get("prompt_tokens") or 0)
        completion_tokens = int(item.get("completion_tokens") or 0)
        cached_tokens = int(item.get("cached_tokens") or 0)
        input_price, output_price, cache_price = prices.get((provider, model), (0.0, 0.0, None))
        cost = compute_cost(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            input_per_1m=input_price,
            output_per_1m=output_price,
            cache_hit_per_1m=cache_price,
        )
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
                cost_usd=cost,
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
    cost_limit_usd: float | None,
) -> UsageQuota:
    """新增或更新配额；user_id=None 表示全局默认。"""
    if period not in PERIODS:
        raise ValueError("period 只能是 daily 或 monthly")
    for value, name in ((token_limit, "token_limit"), (cost_limit_usd, "cost_limit_usd")):
        if value is not None and value < 0:
            raise ValueError(f"{name} 不能为负数")
    condition = UsageQuota.user_id.is_(None) if user_id is None else UsageQuota.user_id == user_id
    row = await session.scalar(
        select(UsageQuota).where(condition, UsageQuota.period == period).limit(1)
    )
    if row is None:
        row = UsageQuota(user_id=user_id, period=period)
    row.token_limit = token_limit
    row.cost_limit_usd = Decimal(str(cost_limit_usd)) if cost_limit_usd is not None else None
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
            "cost_limit_usd": (
                float(row.cost_limit_usd) if row.cost_limit_usd is not None else None
            ),
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }
        for row in rows
    ]


async def set_price(
    session: AsyncSession,
    provider: str,
    model: str,
    input_per_1m: float,
    output_per_1m: float,
    cache_hit_per_1m: float | None = None,
) -> LlmPrice:
    """新增或更新模型单价（每百万 token）。"""
    for value, name in (
        (input_per_1m, "input_per_1m"),
        (output_per_1m, "output_per_1m"),
        (cache_hit_per_1m, "cache_hit_per_1m"),
    ):
        if value is not None and value < 0:
            raise ValueError(f"{name} 不能为负数")
    row = await session.get(LlmPrice, (provider, model))
    if row is None:
        row = LlmPrice(provider=provider, model=model)
    row.input_per_1m = Decimal(str(input_per_1m))
    row.output_per_1m = Decimal(str(output_per_1m))
    row.cache_hit_per_1m = Decimal(str(cache_hit_per_1m)) if cache_hit_per_1m is not None else None
    row.updated_at = dt.datetime.now(dt.UTC)
    session.add(row)
    await session.commit()
    return row


async def list_prices(session: AsyncSession) -> list[dict[str, Any]]:
    rows = (
        await session.scalars(select(LlmPrice).order_by(LlmPrice.provider, LlmPrice.model))
    ).all()
    return [
        {
            "provider": row.provider,
            "model": row.model,
            "input_per_1m": float(row.input_per_1m),
            "output_per_1m": float(row.output_per_1m),
            "cache_hit_per_1m": (
                float(row.cache_hit_per_1m) if row.cache_hit_per_1m is not None else None
            ),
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
    """按 user/workspace/agent/model 聚合区间内用量与费用。"""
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
            func.coalesce(func.sum(LlmUsage.cost_usd), 0),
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
            "cost_usd": float(cost or 0),
        }
        for group, prompt_tokens, completion_tokens, cost in rows.all()
    ]
