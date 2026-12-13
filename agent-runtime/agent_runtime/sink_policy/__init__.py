"""工具 sink 策略：执行前的确定性 allow/require_approval/block 判断。"""

from .engine import evaluate_sink
from .models import RiskLevel, SinkDecision, SinkEvaluation

__all__ = ["RiskLevel", "SinkDecision", "SinkEvaluation", "evaluate_sink"]
