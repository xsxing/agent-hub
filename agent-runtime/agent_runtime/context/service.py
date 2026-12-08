"""上下文压缩服务：预算 -> 工具清理 -> 结构化累计摘要 -> 失败降级。

典型调用（图节点 ``prepare_context``）：

    result = await compress_context(
        messages=state["messages"],
        summary=state.get("summary"),
        model_config=effective_config,
        llm_call=summary_llm_call,
        tools=tool_schema,
        calibration=state.get("calibration"),
        last_prompt_tokens=state.get("last_prompt_tokens"),
        last_estimated_tokens=state.get("context_tokens"),
    )
    model_input = result.messages

服务保证：
- 未超过触发阈值时不做任何裁剪（``stats.compressed is False``）；
- 超过阈值先清理旧工具结果，仍超阈值再生成/合并结构化摘要；
- 摘要失败、超时或 JSON 非法时绝不抛给调用方，降级为工具清理 + 最近窗口截断；
- 返回的 messages 是可直接发给模型的列表，若存在摘要则已注入 system 摘要消息；
- 任何摘要/降级原因都不包含凭据。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .budget import (
    DEFAULT_TARGET_RATIO,
    DEFAULT_TRIGGER_RATIO,
    ContextBudget,
    compute_budget,
)
from .pruning import PruneResult, prune_tool_results
from .summary import (
    SummaryError,
    build_summary_prompt,
    is_empty_summary,
    is_summary_message,
    merge_summaries,
    normalize_summary,
    parse_summary_response,
    redact_secrets,
    render_summary,
    summary_to_message,
)
from .tokens import (
    TextEstimator,
    TokenCalibration,
    estimate_messages,
    estimate_tokens,
    message_content_text,
    message_role,
    replace_message_content,
    truncate_text_to_tokens,
)

SummaryLLM = Callable[[list[dict[str, Any]]], Awaitable[Any]]


@dataclass(frozen=True)
class CompressionStats:
    """一次压缩的统计，供事件与 /context 接口使用。"""

    budget: ContextBudget
    compressed: bool = False
    degraded: bool = False
    pruned_tool_results: int = 0
    truncated_tool_results: int = 0
    summarized_messages: int = 0
    trimmed_messages: int = 0
    estimated_before: int = 0
    estimated_after: int = 0
    calibration_ratio: float = 1.0
    summary_version: int = 0
    degrade_reason: str | None = None
    warning: str | None = None
    # 缓存重置原因：本次压缩改变了稳定前缀，供运行指标记录；未压缩时为 None。
    cache_reset_reason: str | None = None

    @property
    def trigger_tokens(self) -> int:
        return self.budget.trigger_tokens

    @property
    def target_tokens(self) -> int:
        return self.budget.target_tokens


@dataclass(frozen=True)
class CompressionResult:
    """压缩结果；messages 可直接作为模型输入。"""

    messages: list[Any]
    summary: dict[str, Any] | None
    stats: CompressionStats


def _template_for(messages: list[Any]) -> Any:
    return next((message for message in messages if not isinstance(message, dict)), None)


def _summary_version(summary: dict[str, Any] | None) -> int:
    value = normalize_summary(summary).get("version")
    return value if isinstance(value, int) else 0


def _covered_messages(summary: dict[str, Any] | None) -> int:
    value = normalize_summary(summary).get("covered_messages")
    return value if isinstance(value, int) else 0


def _split_static_prefix(messages: list[Any]) -> tuple[list[Any], list[Any]]:
    """拆出开头连续的、非摘要的 system 消息（system prompt 优先保留）。"""
    index = 0
    while (
        index < len(messages)
        and message_role(messages[index]) == "system"
        and not is_summary_message(messages[index])
    ):
        index += 1
    return messages[:index], messages[index:]


def _input_tokens(
    messages: list[Any],
    summary: dict[str, Any] | None,
    estimator: TextEstimator,
    *,
    include_summary: bool,
) -> int:
    total = estimate_messages(messages, estimator)
    if include_summary and summary:
        total += estimator(render_summary(summary))
    return total


def _ensure_summary_message(
    messages: list[Any], summary: dict[str, Any] | None, template: Any
) -> list[Any]:
    """摘要不在 messages 里时，按层序插到 system prompt 之后。"""
    if not summary or is_empty_summary(summary):
        return messages
    if any(is_summary_message(message) for message in messages):
        return messages
    summary_message = summary_to_message(summary, template=template)
    if summary_message is None:
        return messages
    static, rest = _split_static_prefix(messages)
    return [*static, summary_message, *rest]


def _choose_split(body: list[Any], keep_tokens: int, estimator: TextEstimator) -> int:
    """从尾部按 token 预算选最近窗口起点；向前扩展避免孤立 tool 消息。"""
    if not body:
        return 0
    tokens = 0
    split = len(body)
    for index in range(len(body) - 1, -1, -1):
        message_tokens = estimate_messages([body[index]], estimator)
        if tokens + message_tokens > keep_tokens and split < len(body):
            break
        tokens += message_tokens
        split = index
    # 最近窗口若以 tool 消息开头，向前包含对应的 assistant tool_calls 消息，
    # 保持调用与结果成组。
    while split > 0 and message_role(body[split]) == "tool":
        split -= 1
    return split


def _fit_messages_to_budget(
    static: list[Any],
    summary_message: Any | None,
    recent: list[Any],
    max_tokens: int,
    estimator: TextEstimator,
) -> tuple[list[Any], int]:
    """裁剪最近窗口到预算内；保留静态层与摘要层。

    返回 ``(messages, trimmed)``。从最旧的消息开始丢弃；丢弃后若窗口以 tool
    消息开头，继续丢弃该孤立结果。仍超预算时截断最后一条消息正文。
    """
    tail = list(recent)
    trimmed = 0

    def build() -> list[Any]:
        return [*static, *([summary_message] if summary_message is not None else []), *tail]

    while tail and len(tail) > 1 and estimate_messages(build(), estimator) > max_tokens:
        tail.pop(0)
        trimmed += 1
        while tail and message_role(tail[0]) == "tool":
            tail.pop(0)
            trimmed += 1

    if tail and estimate_messages(build(), estimator) > max_tokens:
        head = [*static, *([summary_message] if summary_message is not None else [])]
        other_tokens = estimate_messages([*head, *tail[:-1]], estimator)
        body_budget = max(1, max_tokens - other_tokens)
        last = tail[-1]
        text = message_content_text(last)
        if text:
            marker = "\n[内容已截断]"
            keep = max(1, body_budget - estimator(marker))
            tail[-1] = replace_message_content(
                last, truncate_text_to_tokens(text, keep, estimator) + marker
            )
            trimmed += 1
    return build(), trimmed


def _degraded_result(
    current: list[Any],
    summary: dict[str, Any] | None,
    error: BaseException | str,
    *,
    budget: ContextBudget,
    estimator: TextEstimator,
    calibration: TokenCalibration,
    pruned: PruneResult,
    before: int,
) -> CompressionResult:
    """摘要失败时的兜底：工具清理（已做）+ 最近窗口截断。"""
    static, rest = _split_static_prefix(current)
    body = [message for message in rest if not is_summary_message(message)]
    template = _template_for(current)
    summary_message = summary_to_message(summary, template=template) if summary else None
    messages, trimmed = _fit_messages_to_budget(
        static, summary_message, body, budget.target_tokens, estimator
    )
    after = calibration.apply(estimate_messages(messages, estimator))
    reason = redact_secrets(f"{type(error).__name__}: {error}")[:300]
    return CompressionResult(
        messages=messages,
        summary=summary,
        stats=CompressionStats(
            budget=budget,
            compressed=True,
            degraded=True,
            pruned_tool_results=pruned.cleaned,
            truncated_tool_results=pruned.truncated,
            trimmed_messages=trimmed,
            estimated_before=before,
            estimated_after=after,
            calibration_ratio=calibration.ratio,
            summary_version=_summary_version(summary),
            degrade_reason=reason,
            warning=budget.warning,
            cache_reset_reason="compression",
        ),
    )


async def compress_context(
    messages: list[Any],
    summary: dict[str, Any] | None,
    model_config: Any,
    llm_call: SummaryLLM,
    *,
    tools: Any = None,
    budget: ContextBudget | None = None,
    estimator: TextEstimator | None = None,
    trigger_ratio: float = DEFAULT_TRIGGER_RATIO,
    target_ratio: float = DEFAULT_TARGET_RATIO,
    output_reserve: int | None = None,
    tool_reserve: int | None = None,
    keep_recent_tool_results: int = 4,
    max_tool_result_tokens: int = 512,
    summary_timeout: float | None = 30.0,
    calibration: TokenCalibration | None = None,
    last_prompt_tokens: int | None = None,
    last_estimated_tokens: int | None = None,
) -> CompressionResult:
    """按模型窗口压缩上下文。

    ``model_config`` 需暴露 ``context_window`` / ``provider`` / ``model`` / ``base_url``
    中的可用字段（dict 或对象均可）。``llm_call`` 接收摘要 prompt 消息列表，返回
    文本或带 ``content`` 的对象；失败/超时会被降级处理。
    """
    estimator = estimator or estimate_tokens
    calibration = calibration or TokenCalibration()
    if last_prompt_tokens is not None and last_estimated_tokens is not None:
        calibration.observe(last_estimated_tokens, last_prompt_tokens)

    current_budget = budget or compute_budget(
        model_config,
        tools=tools,
        output_reserve=output_reserve,
        tool_reserve=tool_reserve,
        trigger_ratio=trigger_ratio,
        target_ratio=target_ratio,
        estimator=estimator,
    )
    original = list(messages)
    template = _template_for(original)
    summary_in_messages = any(is_summary_message(message) for message in original)
    before = calibration.apply(
        _input_tokens(original, summary, estimator, include_summary=not summary_in_messages)
    )

    if before <= current_budget.trigger_tokens:
        final_messages = _ensure_summary_message(original, summary, template)
        after = calibration.apply(estimate_messages(final_messages, estimator))
        return CompressionResult(
            messages=final_messages,
            summary=summary,
            stats=CompressionStats(
                budget=current_budget,
                compressed=False,
                estimated_before=before,
                estimated_after=after,
                calibration_ratio=calibration.ratio,
                summary_version=_summary_version(summary),
                warning=current_budget.warning,
                cache_reset_reason=None,
            ),
        )

    pruned = prune_tool_results(
        original,
        keep_recent=keep_recent_tool_results,
        max_tool_result_tokens=max_tool_result_tokens,
        estimator=estimator,
    )
    current = pruned.messages
    after_prune = calibration.apply(
        _input_tokens(current, summary, estimator, include_summary=not summary_in_messages)
    )
    if after_prune <= current_budget.trigger_tokens:
        final_messages = _ensure_summary_message(current, summary, template)
        after = calibration.apply(estimate_messages(final_messages, estimator))
        pruned_only = bool(pruned.cleaned or pruned.truncated)
        return CompressionResult(
            messages=final_messages,
            summary=summary,
            stats=CompressionStats(
                budget=current_budget,
                compressed=pruned_only,
                pruned_tool_results=pruned.cleaned,
                truncated_tool_results=pruned.truncated,
                estimated_before=before,
                estimated_after=after,
                calibration_ratio=calibration.ratio,
                summary_version=_summary_version(summary),
                warning=current_budget.warning,
                cache_reset_reason="compression" if pruned_only else None,
            ),
        )

    static, rest = _split_static_prefix(current)
    body = [message for message in rest if not is_summary_message(message)]
    if not body:
        return _degraded_result(
            current,
            summary,
            SummaryError("没有可摘要的历史消息"),
            budget=current_budget,
            estimator=estimator,
            calibration=calibration,
            pruned=pruned,
            before=before,
        )

    static_tokens = estimate_messages(static, estimator)
    summary_reserve = estimator(render_summary(summary)) if summary else 512
    summary_reserve = min(summary_reserve, max(128, current_budget.target_tokens // 3))
    recent_budget = max(1, current_budget.target_tokens - static_tokens - summary_reserve)
    split = _choose_split(body, recent_budget, estimator)
    to_summarize = body[:split]
    recent = body[split:]

    if not to_summarize:
        return _degraded_result(
            current,
            summary,
            SummaryError("最近窗口已占满预算，没有可摘要的较早消息"),
            budget=current_budget,
            estimator=estimator,
            calibration=calibration,
            pruned=pruned,
            before=before,
        )

    try:
        prompt = build_summary_prompt(summary, to_summarize)
        if summary_timeout is not None and summary_timeout > 0:
            response = await asyncio.wait_for(llm_call(prompt), timeout=summary_timeout)
        else:
            response = await llm_call(prompt)
        new_summary = parse_summary_response(response)
        merged = merge_summaries(summary, new_summary)
        merged["version"] = _summary_version(summary) + 1
        merged["covered_messages"] = _covered_messages(summary) + len(to_summarize)
        summary_message = summary_to_message(merged, template=template)
        if summary_message is None:
            raise SummaryError("合并后的摘要为空")
        new_messages, trimmed = _fit_messages_to_budget(
            static, summary_message, recent, current_budget.target_tokens, estimator
        )
        after = calibration.apply(estimate_messages(new_messages, estimator))
        return CompressionResult(
            messages=new_messages,
            summary=merged,
            stats=CompressionStats(
                budget=current_budget,
                compressed=True,
                degraded=False,
                pruned_tool_results=pruned.cleaned,
                truncated_tool_results=pruned.truncated,
                summarized_messages=len(to_summarize),
                trimmed_messages=trimmed,
                estimated_before=before,
                estimated_after=after,
                calibration_ratio=calibration.ratio,
                summary_version=merged["version"],
                warning=current_budget.warning,
                cache_reset_reason="compression",
            ),
        )
    except Exception as exc:
        return _degraded_result(
            current,
            summary,
            exc,
            budget=current_budget,
            estimator=estimator,
            calibration=calibration,
            pruned=pruned,
            before=before,
        )


__all__ = [
    "CompressionResult",
    "CompressionStats",
    "SummaryLLM",
    "compress_context",
]
