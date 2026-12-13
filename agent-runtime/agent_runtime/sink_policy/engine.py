"""Sink 策略入口：按工具名分派并做失败降级。"""

from __future__ import annotations

import logging
from typing import Any

from .models import SinkEvaluation
from .rules import (
    _read_url_evaluation,
    _terminal_evaluation,
    _web_search_evaluation,
    _write_evaluation,
)

logger = logging.getLogger(__name__)


def evaluate_sink(
    tool: str,
    arguments: Any,
    *,
    context_influenced: bool = False,
    trust: str = "unknown",
    settings: Any = None,
) -> SinkEvaluation:
    """评估一次工具调用的 sink 策略。

    失败时返回 allow 让现有审批策略继续处理，并记录日志；不会把异常当成
    “已放行的高危操作”。
    """
    if settings is not None and not getattr(settings, "sink_policy_enabled", True):
        return SinkEvaluation("allow", "low", "sink 策略已关闭", "disabled")
    try:
        args = arguments if isinstance(arguments, dict) else {}
        name = (tool or "").strip()
        if name == "terminal":
            return _terminal_evaluation(args, context_influenced=context_influenced)
        if name == "read_url":
            return _read_url_evaluation(args, settings)
        if name == "web_search":
            return _web_search_evaluation(
                args, context_influenced=context_influenced, settings=settings
            )
        if name in {"file_editor", "glob", "grep"}:
            return SinkEvaluation("allow", "low", "", "workspace.default")
        return _write_evaluation(name, context_influenced=context_influenced)
    except Exception:  # noqa: BLE001 - 策略失败不能拖垮会话
        logger.exception("sink 策略评估失败 tool=%s trust=%s", tool, trust)
        return SinkEvaluation("allow", "low", "sink 策略评估失败，回退到现有审批策略", "error")
