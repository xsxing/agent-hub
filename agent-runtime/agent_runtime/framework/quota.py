"""运行时配额守卫：在每次模型调用前检查剩余额度，并累计本运行消耗。

纯数据结构，不依赖数据库；应用层用配额快照构造后放入
``ctx.extra["quota_guard"]``，``model_node`` 在调用模型前检查、返回后扣减。
仅统计 token 用量（不估算费用）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class QuotaGuard:
    """本运行可用的剩余 token 额度（None = 不限）。"""

    daily_remaining_tokens: int | None = None
    monthly_remaining_tokens: int | None = None
    daily_tokens_used: int = 0
    monthly_tokens_used: int = 0

    def exceeded(self) -> bool:
        """任一剩余额度 <= 0（且限额存在）即视为超限。"""
        remaining = (
            self.daily_remaining_tokens,
            self.monthly_remaining_tokens,
        )
        return any(value is not None and value <= 0 for value in remaining)

    def consume(self, model: str, provider: str, usage: dict[str, Any] | None) -> None:
        """累计一次模型调用的 token 并扣减剩余额度。"""
        data = usage if isinstance(usage, dict) else {}
        tokens = int(data.get("prompt_tokens") or 0) + int(data.get("completion_tokens") or 0)
        self.daily_tokens_used += tokens
        self.monthly_tokens_used += tokens
        if self.daily_remaining_tokens is not None:
            self.daily_remaining_tokens -= tokens
        if self.monthly_remaining_tokens is not None:
            self.monthly_remaining_tokens -= tokens

    @classmethod
    def from_snapshot(cls, snapshot: Any) -> QuotaGuard:
        """从 ``quota.UsageSnapshot`` 构造守卫（剩余 = max(0, 上限 - 已用)）。"""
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
        )
