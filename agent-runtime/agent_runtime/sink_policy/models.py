"""Sink 策略结果模型。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

SinkDecision = Literal["allow", "require_approval", "block"]
RiskLevel = Literal["low", "medium", "high"]


@dataclass(frozen=True)
class SinkEvaluation:
    """一次工具调用的 sink 策略结果。"""

    decision: SinkDecision
    risk_level: RiskLevel = "low"
    reason: str = ""
    rule: str = "default"

    @property
    def blocked(self) -> bool:
        return self.decision == "block"

    @property
    def requires_approval(self) -> bool:
        return self.decision == "require_approval"
