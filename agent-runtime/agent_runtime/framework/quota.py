"""运行时配额守卫：在每次模型调用前检查剩余额度，并累计本运行消耗。

纯数据结构，不依赖数据库；应用层用配额快照与价格表构造后放入
``ctx.extra["quota_guard"]``，``model_node`` 在调用模型前检查、返回后扣减。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

PriceMap = dict[tuple[str, str], tuple[float, float, float | None]]


@dataclass
class QuotaGuard:
    """本运行可用的剩余额度（None = 不限）与单价表。"""

    daily_remaining_tokens: int | None = None
    monthly_remaining_tokens: int | None = None
    daily_remaining_cost: float | None = None
    monthly_remaining_cost: float | None = None
    prices: PriceMap = field(default_factory=dict)
    daily_tokens_used: int = 0
    monthly_tokens_used: int = 0
    daily_cost_used: float = 0.0
    monthly_cost_used: float = 0.0

    def exceeded(self) -> bool:
        """任一剩余额度 <= 0（且限额存在）即视为超限。"""
        remaining = (
            self.daily_remaining_tokens,
            self.monthly_remaining_tokens,
            self.daily_remaining_cost,
            self.monthly_remaining_cost,
        )
        return any(value is not None and value <= 0 for value in remaining)

    def _cost(self, provider: str, model: str, usage: dict[str, Any]) -> float:
        input_price, output_price, cache_price = self.prices.get(
            (provider, model), (0.0, 0.0, None)
        )
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        cached = max(0, min(int(usage.get("cache_hit_tokens") or 0), prompt))
        effective_cache = input_price if cache_price is None else cache_price
        return (
            (prompt - cached) * input_price + cached * effective_cache + completion * output_price
        ) / 1_000_000

    def consume(self, model: str, provider: str, usage: dict[str, Any] | None) -> None:
        """累计一次模型调用的 token 与费用并扣减剩余额度。"""
        data = usage if isinstance(usage, dict) else {}
        tokens = int(data.get("prompt_tokens") or 0) + int(data.get("completion_tokens") or 0)
        cost = self._cost(provider, model, data)
        self.daily_tokens_used += tokens
        self.monthly_tokens_used += tokens
        self.daily_cost_used += cost
        self.monthly_cost_used += cost
        if self.daily_remaining_tokens is not None:
            self.daily_remaining_tokens -= tokens
        if self.monthly_remaining_tokens is not None:
            self.monthly_remaining_tokens -= tokens
        if self.daily_remaining_cost is not None:
            self.daily_remaining_cost -= cost
        if self.monthly_remaining_cost is not None:
            self.monthly_remaining_cost -= cost

    @classmethod
    def from_snapshot(cls, snapshot: Any, prices: PriceMap | None = None) -> QuotaGuard:
        """从 ``quota.UsageSnapshot`` 构造守卫（剩余 = max(0, 上限 - 已用)）。"""

        def remaining(limit: int | float | None, used: int | float) -> float | None:
            if limit is None:
                return None
            return max(0, limit - used)

        return cls(
            daily_remaining_tokens=(
                None
                if snapshot.daily_token_limit is None
                else int(max(0, snapshot.daily_token_limit - snapshot.daily_tokens_used))
            ),
            monthly_remaining_tokens=(
                None
                if snapshot.monthly_token_limit is None
                else int(max(0, snapshot.monthly_token_limit - snapshot.monthly_tokens_used))
            ),
            daily_remaining_cost=remaining(snapshot.daily_cost_limit, snapshot.daily_cost_used),
            monthly_remaining_cost=remaining(
                snapshot.monthly_cost_limit, snapshot.monthly_cost_used
            ),
            prices=prices or {},
        )
