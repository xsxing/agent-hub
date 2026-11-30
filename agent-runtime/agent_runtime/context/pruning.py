"""旧工具结果清理。

规则：
- 保留最近 ``keep_recent`` 条工具结果原文；
- 更早的工具结果替换为引用（工具名、tool_call_id、原始 token 数、短摘要）；
- 最近结果若超过 ``max_tool_result_tokens`` 也截断，并附上引用信息；
- 只改 tool 消息的 content，不移动/删除消息，因此 tool_call_id 与 assistant
  的 ``tool_calls`` 对应关系保持不变。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .summary import redact_secrets
from .tokens import (
    TextEstimator,
    estimate_messages,
    estimate_tokens,
    is_tool_message,
    message_content_text,
    message_role,
    message_tool_call_id,
    message_tool_calls,
    replace_message_content,
    tool_call_name,
    truncate_text_to_tokens,
)
from .tokens import tool_call_id as _call_id

CLEANED_PREFIX = "[已清理工具结果]"
TRUNCATED_MARKER = "[输出已截断]"

_MAX_EXCERPT_CHARS = 160


@dataclass(frozen=True)
class PruneResult:
    """工具结果清理结果。"""

    messages: list[Any]
    cleaned: int
    truncated: int
    tokens_before: int
    tokens_after: int

    @property
    def removed_tokens(self) -> int:
        return max(0, self.tokens_before - self.tokens_after)


def _tool_names_by_call_id(messages: list[Any]) -> dict[str, str]:
    """从 assistant 的 tool_calls 建立 tool_call_id -> 工具名映射。"""
    names: dict[str, str] = {}
    for message in messages:
        if message_role(message) != "assistant":
            continue
        for call in message_tool_calls(message):
            call_id = _call_id(call)
            if call_id:
                names[call_id] = tool_call_name(call)
    return names


def _excerpt(text: str) -> str:
    compact = " ".join(text.split())
    if not compact:
        return ""
    if len(compact) > _MAX_EXCERPT_CHARS:
        compact = compact[:_MAX_EXCERPT_CHARS] + "…"
    return redact_secrets(compact)


def _reference_text(text: str, name: str, call_id: str, tokens: int) -> str:
    parts = [f"{CLEANED_PREFIX} 工具={name or 'unknown'}"]
    if call_id:
        parts.append(f"引用={call_id}")
    parts.append(f"原始约 {tokens} tokens")
    excerpt = _excerpt(text)
    if excerpt:
        parts.append(f"摘要={excerpt}")
    return "; ".join(parts)


def _truncated_text(
    text: str, name: str, call_id: str, max_tokens: int, estimator: TextEstimator
) -> str:
    original = estimator(text)
    marker_parts = [f"{TRUNCATED_MARKER} 工具={name or 'unknown'}"]
    if call_id:
        marker_parts.append(f"引用={call_id}")
    marker_parts.append(f"原始约 {original} tokens")
    marker = "\n" + "; ".join(marker_parts)
    body_budget = max(1, max_tokens - estimator(marker))
    body = truncate_text_to_tokens(text, body_budget, estimator)
    return (body or "[内容为空]") + marker


def prune_tool_results(
    messages: list[Any],
    *,
    keep_recent: int = 4,
    max_tool_result_tokens: int = 512,
    estimator: TextEstimator | None = None,
) -> PruneResult:
    """执行工具结果清理，返回新消息列表与统计。"""
    estimator = estimator or estimate_tokens
    keep_recent = max(0, int(keep_recent))
    max_tool_result_tokens = max(1, int(max_tool_result_tokens))

    names = _tool_names_by_call_id(messages)
    tool_indices = [index for index, message in enumerate(messages) if is_tool_message(message)]
    protected = set(tool_indices[-keep_recent:]) if keep_recent else set()

    result = list(messages)
    cleaned = 0
    truncated = 0
    for index in tool_indices:
        message = messages[index]
        text = message_content_text(message)
        call_id = message_tool_call_id(message)
        name = names.get(call_id, "")
        if index in protected:
            if estimator(text) <= max_tool_result_tokens:
                continue
            result[index] = replace_message_content(
                message, _truncated_text(text, name, call_id, max_tool_result_tokens, estimator)
            )
            truncated += 1
        else:
            result[index] = replace_message_content(
                message, _reference_text(text, name, call_id, estimator(text))
            )
            cleaned += 1

    before = estimate_messages(messages, estimator)
    after = estimate_messages(result, estimator)
    return PruneResult(
        messages=result,
        cleaned=cleaned,
        truncated=truncated,
        tokens_before=before,
        tokens_after=after,
    )


def tool_name_for_message(message: Any, names: dict[str, str] | None = None) -> str:
    """读取 tool 消息对应的工具名（供外部展示/统计）。"""
    call_id = message_tool_call_id(message)
    if names is not None:
        return names.get(call_id, "")
    return ""


__all__ = [
    "CLEANED_PREFIX",
    "TRUNCATED_MARKER",
    "PruneResult",
    "prune_tool_results",
    "tool_name_for_message",
]
