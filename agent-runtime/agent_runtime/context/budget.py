"""模型感知的上下文预算。

预算 = 模型上下文窗口 - 输出预留 - 工具 schema 预留。触发阈值默认取可用预算的
80%，压缩目标取触发阈值的 60%（滞回，避免刚压缩完又立即重复压缩）。

窗口取值顺序：
1. 模型配置里的 ``context_window``（正整数）；
2. 已知模型预设（DeepSeek / GLM 常见模型）；
3. 已知供应商预设；
4. 保守默认窗口，并返回可诊断的警告。

``model_config`` 既可以是 Hub Server ``/api/model-config/current`` 返回的 dict，
也可以是任何带有同名属性的对象；这样图节点无需依赖具体配置类型。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from .tokens import TextEstimator, estimate_tokens

logger = logging.getLogger(__name__)

DEFAULT_CONTEXT_WINDOW = 32_768
DEFAULT_OUTPUT_RESERVE = 4_096
DEFAULT_TOOL_RESERVE = 2_048
DEFAULT_TRIGGER_RATIO = 0.8
DEFAULT_TARGET_RATIO = 0.6

# 供应商兜底窗口（模型名无法识别时使用）。
PROVIDER_CONTEXT_WINDOWS: dict[str, int] = {
    "deepseek": 131_072,
    "glm": 131_072,
}

# 常见模型预设；匹配时先精确名，再按最长前缀。
MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    "deepseek-chat": 131_072,
    "deepseek-reasoner": 131_072,
    "deepseek-flash": 131_072,
    "deepseek-v4-pro": 131_072,
    "glm-4.6": 200_000,
    "glm-4.5": 131_072,
    "glm-4.5-air": 131_072,
}

_WARNED_DEFAULTS: set[tuple[str, str]] = set()


@dataclass(frozen=True)
class ContextBudget:
    """一次模型调用可用的上下文预算。"""

    context_window: int
    output_reserve: int
    tool_reserve: int
    usable_tokens: int
    trigger_ratio: float
    trigger_tokens: int
    target_ratio: float
    target_tokens: int
    source: str
    warning: str | None = None


def _field(model_config: Any, name: str, default: Any = None) -> Any:
    if isinstance(model_config, dict):
        return model_config.get(name, default)
    return getattr(model_config, name, default)


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _infer_provider(model_config: Any) -> str:
    provider = str(_field(model_config, "provider", "") or "").strip().lower()
    if provider in PROVIDER_CONTEXT_WINDOWS:
        return provider
    base_url = str(_field(model_config, "base_url", "") or "").lower()
    if "deepseek" in base_url:
        return "deepseek"
    if "bigmodel" in base_url:
        return "glm"
    model = str(_field(model_config, "model", "") or "").strip().lower()
    if model.startswith("glm"):
        return "glm"
    if model.startswith("deepseek"):
        return "deepseek"
    return provider


def _model_window(model: str) -> int | None:
    model = model.strip().lower()
    if not model:
        return None
    exact = MODEL_CONTEXT_WINDOWS.get(model)
    if exact:
        return exact
    for prefix, window in sorted(
        MODEL_CONTEXT_WINDOWS.items(), key=lambda item: len(item[0]), reverse=True
    ):
        if model.startswith(prefix):
            return window
    return None


def resolve_context_window(model_config: Any) -> tuple[int, str, str | None]:
    """解析 ``(窗口, 来源, 警告)``；来源为 config/model/provider/default。"""
    configured = _positive_int(_field(model_config, "context_window", None))
    if configured is not None:
        return configured, "config", None

    model = str(_field(model_config, "model", "") or "")
    model_window = _model_window(model)
    if model_window is not None:
        return model_window, "model", None

    provider = _infer_provider(model_config)
    provider_window = PROVIDER_CONTEXT_WINDOWS.get(provider)
    if provider_window is not None:
        return provider_window, "provider", None

    warning = (
        f"模型 {model or '<unknown>'} 未配置 context_window 且供应商预设未知，"
        f"使用保守默认窗口 {DEFAULT_CONTEXT_WINDOW} tokens"
    )
    key = (model.lower(), provider)
    if key not in _WARNED_DEFAULTS:
        _WARNED_DEFAULTS.add(key)
        logger.warning(warning)
    return DEFAULT_CONTEXT_WINDOW, "default", warning


def compute_budget(
    model_config: Any,
    *,
    tools: Any = None,
    output_reserve: int | None = None,
    tool_reserve: int | None = None,
    trigger_ratio: float = DEFAULT_TRIGGER_RATIO,
    target_ratio: float = DEFAULT_TARGET_RATIO,
    estimator: TextEstimator | None = None,
) -> ContextBudget:
    """按生效模型配置计算触发阈值与压缩目标。

    ``tools`` 为 None 时使用默认工具预留；显式传入空列表表示本次无工具，预留为 0。
    ``target_ratio`` 相对触发阈值，默认 0.6（即压缩到阈值以下约 60%）。
    """
    if not 0 < trigger_ratio <= 1:
        raise ValueError("trigger_ratio 必须在 (0, 1] 区间")
    if not 0 < target_ratio <= 1:
        raise ValueError("target_ratio 必须在 (0, 1] 区间")
    estimator = estimator or estimate_tokens

    context_window, source, warning = resolve_context_window(model_config)
    out_reserve = max(0, int(DEFAULT_OUTPUT_RESERVE if output_reserve is None else output_reserve))
    if tool_reserve is None:
        if tools is None:
            tool_res = DEFAULT_TOOL_RESERVE
        elif tools:
            encoded = json.dumps(tools, ensure_ascii=False, default=str)
            tool_res = max(0, estimator(encoded))
        else:
            tool_res = 0
    else:
        tool_res = max(0, int(tool_reserve))

    usable = max(1, context_window - out_reserve - tool_res)
    trigger = max(1, int(usable * trigger_ratio))
    target = max(1, int(trigger * target_ratio))
    return ContextBudget(
        context_window=context_window,
        output_reserve=out_reserve,
        tool_reserve=tool_res,
        usable_tokens=usable,
        trigger_ratio=trigger_ratio,
        trigger_tokens=trigger,
        target_ratio=target_ratio,
        target_tokens=target,
        source=source,
        warning=warning,
    )


__all__ = [
    "DEFAULT_CONTEXT_WINDOW",
    "DEFAULT_OUTPUT_RESERVE",
    "DEFAULT_TARGET_RATIO",
    "DEFAULT_TOOL_RESERVE",
    "DEFAULT_TRIGGER_RATIO",
    "MODEL_CONTEXT_WINDOWS",
    "PROVIDER_CONTEXT_WINDOWS",
    "ContextBudget",
    "compute_budget",
    "resolve_context_window",
]
