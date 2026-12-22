"""LangGraph 图运行时：prepare_context -> model -> execute_tools/finish。

本模块替代原自研 ``while`` 循环，保留对外的 :func:`build_messages` 与
:func:`run` 签名。图状态只包含可持久化的普通数据；请求级的 gateway、
ToolContext、已解析工具与事件 sink 通过闭包注入，不进入 checkpoint。

审批使用 LangGraph ``interrupt()``：执行写/破坏性工具前暂停，调用方用
``Command(resume={"decision": "approve"|"reject"|"cancel", ...})`` 恢复。
中断通过 :class:`AgentInterrupted` 抛出，应用层负责持久化待审批项并返回
``requires_approval``；本模块不接触审批表或 API。
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Annotated, Any, TypedDict, cast

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt

from ..citations import (
    CITATIONS_MISSING_WARNING,
    CitationCheckResult,
    CitationSource,
    check_citations,
    citation_correction_instruction,
    extract_citation_sources,
)
from ..context.summary import redact_secrets
from ..context.tokens import content_to_text
from ..observability import (
    record_llm_call,
    record_run,
    record_tokens,
    record_tool_batch,
    record_tool_call,
    span,
)
from ..output_safety import (
    OutputSafetyConfig,
    build_streaming_redactor,
    process_output,
    redact_data,
    redact_output,
)
from ..sink_policy import evaluate_sink
from .llm import LLMConfig, LLMGateway
from .llm_adapter import LLMGatewayChatModel, build_llm_gateway_model, message_text
from .models import (
    AgentResult,
    AgentSpec,
    AssistantMessageEvent,
    CitationsMissingEvent,
    ErrorEvent,
    Event,
    FinishEvent,
    Observation,
    OutputBlockedEvent,
    OutputRedactedEvent,
    ToolCallEvent,
    ToolResultEvent,
    Usage,
    UserMessageEvent,
    is_high_risk_tool,
    is_read_only_tool,
    is_write_tool,
)
from .structured_output import (
    STRUCTURED_OUTPUT_INVALID_TEXT,
    correction_instruction,
    openai_response_format,
    validate_structured_output,
)
from .tools import ResolvedTools, ToolContext, resolve_tools

LOOP_CAP_TEXT = "工具调用次数已达上限，未能完成本次请求，请简化要求后重试。"
QUOTA_CAP_TEXT = "已达到用量配额上限，本次运行已终止。"

# 流式文本回调：``(text_delta, agent_name)``。应用层把增量转成 SSE `delta`；
# 编排场景下子 agent 共用同一个 sink，agent_name 用于标注来源。
TokenSink = Callable[[str, str], Awaitable[None] | None]

# 思考增量回调：``(reasoning_delta, agent_name)``。语义与 TokenSink 一致，
# 应用层把增量转成 SSE `reasoning` 事件；编排场景下子 agent 共用同一 sink。
ReasoningSink = Callable[[str, str], Awaitable[None] | None]

# 单次模型调用的用量增量回调：``(usage_delta, agent_name)``。应用层把增量
# 累加到会话用量并转成 SSE `usage` 事件；编排场景下子 agent 共用同一个 sink。
UsageSink = Callable[[Usage, str], Awaitable[None] | None]

# 审批/压缩/memory 的事件扩展点：通过 ctx.extra["event_extension_sink"] 注入。
# 这些事件暂不进入 agent_events（Event 判别联合），后续能力落地时再持久化。
EXTENSION_APPROVAL_REQUESTED = "approval_requested"
EXTENSION_APPROVAL_RESOLVED = "approval_resolved"
EXTENSION_CONTEXT_COMPRESSED = "context_compressed"
EXTENSION_MEMORY_UPDATED = "memory_updated"
EXTENSION_EVENT_KINDS = (
    EXTENSION_APPROVAL_REQUESTED,
    EXTENSION_APPROVAL_RESOLVED,
    EXTENSION_CONTEXT_COMPRESSED,
    EXTENSION_MEMORY_UPDATED,
)


# 图状态 schema：字段形状见 design D1。运行元数据均可在 checkpoint 中序列化。
class AgentGraphState(TypedDict, total=False):
    messages: Annotated[list[Any], add_messages]
    summary: dict[str, Any]
    summary_version: int
    memory: list[dict[str, Any]]
    memory_context_tokens: int
    cancel_requested: bool
    # 本轮是否已观察到不可信内容；用于审批底线与前端提示。
    context_influenced: bool
    run_id: str
    session_id: str
    agent: str
    last_prompt_tokens: int
    context_tokens: int
    approval: dict[str, Any] | None
    # 运行时内部游标（非对外契约）
    phase: str  # loop / final
    loop_iterations: int
    # 模型步骤计数（1 起）；补充要求的生效步骤
    step_count: int
    pending_tool_calls: list[dict[str, Any]]
    metrics: dict[str, Any]
    diagnostics: dict[str, Any]
    executed_tools: list[str]
    last_text: str
    reply: str | None
    stop_reason: str | None
    finished: bool
    # 按运行累计的思考内容；多次模型调用之间用空行分隔。
    reasoning: str
    # 结构化输出：校验通过后的 JSON 值、校验错误与已用纠正重试次数。
    structured_output: Any | None
    structured_output_error: str | None
    structured_retry_count: int
    structured_retry_pending: bool
    # 引用校验：本轮工具返回的来源、是否已重试与校验元数据。
    citation_sources: list[dict[str, Any]]
    citation_retry_count: int
    citation_retry_pending: bool
    citations: dict[str, Any] | None
    # 输出安全元数据（拦截/脱敏/降级）。
    output_safety: dict[str, Any]


class AgentInterrupted(Exception):
    """图在 ``interrupt()`` 处暂停；调用方应持久化审批并返回 requires_approval。"""

    def __init__(
        self,
        *,
        run_id: str,
        session_id: str,
        interrupts: list[dict[str, Any]],
        state: dict[str, Any] | None = None,
        events: Iterable[Event] | None = None,
        thread_id: str | None = None,
    ):
        self.run_id = run_id
        self.session_id = session_id
        self.interrupts = interrupts
        self.state = state
        self.events = list(events or [])
        # 暂停所在的 LangGraph thread；应用层据此恢复同一 thread（编排子图也会是
        # 子 thread，而不是会话主 thread）。
        self.thread_id = thread_id
        first = interrupts[0].get("value") if interrupts else {}
        self.approval: dict[str, Any] = first if isinstance(first, dict) else {"value": first}
        self.tool = self.approval.get("tool")
        self.arguments_summary = self.approval.get("arguments_summary")
        self.detail = self.approval.get("detail")
        self.influenced_by_untrusted = bool(self.approval.get("influenced_by_untrusted"))
        self.risk_level = self.approval.get("risk_level") or "low"
        self.risk_reason = self.approval.get("risk_reason") or ""
        self.sink_decision = self.approval.get("sink_decision") or "allow"
        super().__init__(f"agent 运行暂停等待审批: {self.tool}")


@dataclass
class _GraphRuntime:
    """一次图运行/恢复所需的请求级依赖（不进入 checkpoint）。"""

    agent: AgentSpec
    gateway: LLMGateway
    config: LLMConfig
    ctx: ToolContext
    event_sink: Callable[[Event], Awaitable[None] | None] | None
    cancel_check: Callable[[], bool | Awaitable[bool]] | None
    run_id: str
    parent_run_id: str | None
    token_sink: TokenSink | None = None
    reasoning_sink: ReasoningSink | None = None
    usage_sink: UsageSink | None = None
    events: list[Event] = field(default_factory=list)
    extension_sink: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None
    resolved: ResolvedTools | None = None
    model: LLMGatewayChatModel | None = None
    spec_by_name: dict[str, Any] = field(default_factory=dict)
    # 运行开始时计算的稳定前缀摘要（工具 + 静态 system + 模型/供应商），
    # 供应用层与上一次运行比较，识别缓存重置原因。
    prefix_signature: str | None = None
    output_config: OutputSafetyConfig | None = None


def build_messages(
    history_rows: Iterable[dict[str, Any]],
    new_message: str | list[dict[str, Any]],
    system_prompt: str,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """system + 最近 limit 条 user/assistant 历史 + 本次用户消息。

    ``new_message`` 与历史行 ``content`` 可以是纯字符串（无图片）或 OpenAI
    多模态内容块数组；本函数只做结构复制，不解析图片内容。
    """
    history = [
        {"role": row["role"], "content": row["content"]}
        for row in history_rows
        if row["role"] in ("user", "assistant")
    ]
    return (
        [{"role": "system", "content": system_prompt}]
        + history[-limit:]
        + [{"role": "user", "content": new_message}]
    )


# ---------------------------------------------------------------------------
# 消息转换与指标
# ---------------------------------------------------------------------------


def _dict_to_message(row: dict[str, Any]) -> BaseMessage:
    """把 build_messages 产出的字典转换为 LangChain 消息。

    ``id`` 用于稳定身份：同一 thread 的后续轮次按 id 覆盖 system prompt，
    而不是追加重复消息。
    """
    role = row.get("role")
    content = row.get("content")
    if content is None:
        content = ""
    message_id = row.get("id")
    if role == "system":
        return SystemMessage(content=content, id=message_id)
    if role == "assistant":
        tool_calls: list[dict[str, Any]] = []
        for call in row.get("tool_calls") or []:
            function = call.get("function") or {}
            arguments = function.get("arguments") or "{}"
            try:
                parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
            except TypeError, ValueError:
                parsed = {}
            tool_calls.append(
                {
                    "name": str(function.get("name", "")),
                    "args": parsed if isinstance(parsed, dict) else {},
                    "id": str(call.get("id", "")),
                    "type": "tool_call",
                }
            )
        return AIMessage(content=content, tool_calls=tool_calls, id=message_id)
    if role == "tool":
        return ToolMessage(
            content=content,
            tool_call_id=str(row.get("tool_call_id", "")),
            id=message_id,
        )
    return HumanMessage(content=content, id=message_id)


def _assistant_tool_calls(message: AIMessage) -> list[dict[str, Any]]:
    """把 AIMessage.tool_calls 归一为图内使用的普通 dict。

    适配器把非 dict 的原始参数保存在 ``additional_kwargs``；这里还原它们，
    让 ``execute_tools`` 继续走“非法参数 -> 未知工具”的既有分支。
    """
    raw_arguments = (message.additional_kwargs or {}).get("raw_tool_arguments") or {}
    calls: list[dict[str, Any]] = []
    for index, call in enumerate(message.tool_calls):
        arguments = raw_arguments.get(str(index), call.get("args"))
        calls.append(
            {
                "name": str(call.get("name", "")),
                "arguments": arguments,
                "id": str(call.get("id", "")),
            }
        )
    return calls


def _message_reasoning(message: AIMessage) -> str:
    """读取一次模型调用的完整思考内容；无内容时返回空串。

    适配器把网关返回的思考放在 ``additional_kwargs["reasoning_content"]``，
    兼容实现也可能放在 ``response_metadata["gateway_reasoning"]``。思考内容
    只按字符串处理，不进入正文。
    """
    additional = message.additional_kwargs or {}
    reasoning = additional.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning:
        return reasoning
    metadata = message.response_metadata or {}
    reasoning = metadata.get("gateway_reasoning")
    if isinstance(reasoning, str):
        return reasoning
    return ""


def _append_reasoning(current: str, incoming: str) -> str:
    """把本次思考追加到运行累计值，模型调用之间用空行分隔。"""
    if not incoming:
        return current
    return f"{current}\n\n{incoming}" if current else incoming


def _normalize_decision(value: Any) -> dict[str, Any]:
    """把 Command(resume=...) 的恢复值归一为 {decision, reason}。"""
    if isinstance(value, dict):
        decision = value.get("decision", value.get("action", "reject"))
        reason = value.get("reason", "")
        return {"decision": str(decision).lower(), "reason": str(reason or "")}
    if isinstance(value, bool):
        return {"decision": "approve" if value else "reject", "reason": ""}
    if isinstance(value, str):
        return {"decision": value.lower(), "reason": ""}
    return {"decision": "reject", "reason": ""}


def summarize_arguments(arguments: Any, *, limit: int = 200) -> dict[str, Any]:
    """生成可安全展示/落库的参数摘要：截断长值并隐藏凭据字段。"""
    if not isinstance(arguments, dict):
        return {"value": str(arguments)[:limit]}
    secret_markers = ("token", "key", "secret", "password", "authorization")
    summary: dict[str, Any] = {}
    for key, value in arguments.items():
        name = str(key)
        if any(marker in name.lower() for marker in secret_markers):
            summary[name] = "***"
        elif isinstance(value, str):
            summary[name] = value if len(value) <= limit else value[: limit - 3] + "..."
        elif isinstance(value, (int, float, bool)) or value is None:
            summary[name] = value
        else:
            try:
                text = json.dumps(value, ensure_ascii=False, default=str)
            except TypeError, ValueError:
                text = str(value)
            summary[name] = text if len(text) <= limit else text[: limit - 3] + "..."
    return summary


_DETAIL_SECRET_MARKERS = (
    "token",
    "key",
    "secret",
    "password",
    "authorization",
    "cookie",
)


def _is_secret_field(name: str) -> bool:
    lowered = name.lower()
    return any(marker in lowered for marker in _DETAIL_SECRET_MARKERS)


def _redact_detail_value(value: Any, *, limit: int, depth: int = 0) -> Any:
    """递归脱敏并限制单值长度；用于审批详情，不截断命令本身。"""
    if depth > 5:
        return "[...]"
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            redacted[name] = (
                "***"
                if _is_secret_field(name)
                else _redact_detail_value(item, limit=limit, depth=depth + 1)
            )
        return redacted
    if isinstance(value, (list, tuple)):
        return [
            _redact_detail_value(item, limit=limit, depth=depth + 1) for item in list(value)[:50]
        ]
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit].rstrip() + "..."
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    text = str(value)
    return text if len(text) <= limit else text[:limit].rstrip() + "..."


def build_approval_detail(
    tool: str,
    arguments: Any,
    *,
    max_chars: int = 8192,
) -> dict[str, Any]:
    """生成审批卡片的完整风险详情；凭据字段脱敏，长内容按上限截断。"""
    limit = max(1, int(max_chars))
    if not isinstance(arguments, dict):
        return {
            "kind": "generic",
            "arguments": {"value": _redact_detail_value(arguments, limit=limit)},
        }
    redacted = _redact_detail_value(arguments, limit=limit)
    detail: dict[str, Any] = {"kind": "generic", "arguments": redacted}
    if tool == "terminal":
        detail["kind"] = "terminal"
        command = redacted.get("command")
        if isinstance(command, str):
            detail["command"] = command
    elif tool == "file_editor":
        detail["kind"] = "file_editor"
        path = redacted.get("path")
        if isinstance(path, str):
            detail["path"] = path
        action = redacted.get("command")
        if isinstance(action, str):
            detail["action"] = action
        for key in ("file_text", "new_str", "old_str"):
            content = redacted.get(key)
            if isinstance(content, str) and content:
                detail["content"] = content
                break
    return detail


def _accumulate_message(metrics: dict[str, Any], message: AIMessage) -> None:
    """把 AIMessage.response_metadata 中的网关指标累加到运行指标。"""
    metadata = message.response_metadata or {}
    usage = metadata.get("gateway_usage") or {}
    if isinstance(usage, dict):
        for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = usage.get(name)
            if isinstance(value, int):
                metrics[name] = (metrics.get(name) or 0) + value
        for name in ("cache_hit_tokens", "cache_miss_tokens", "cache_write_tokens"):
            value = usage.get(name)
            if isinstance(value, int):
                metrics[name] = (metrics.get(name) or 0) + value
    latency = metadata.get("gateway_latency_ms")
    if latency is not None:
        metrics["latency_ms"] = (metrics.get("latency_ms") or 0.0) + float(latency)
    metrics["llm_calls"] = int(metrics.get("llm_calls") or 0) + 1
    attempts_raw = metadata.get("gateway_attempts")
    fallback_raw = metadata.get("gateway_fallback_index")
    retries = (
        max(0, int(attempts_raw) - 1)
        if isinstance(attempts_raw, int) and not isinstance(attempts_raw, bool) and attempts_raw > 0
        else 0
    )
    fallbacks = (
        max(0, int(fallback_raw))
        if isinstance(fallback_raw, int)
        and not isinstance(fallback_raw, bool)
        and fallback_raw >= 0
        else 0
    )
    if retries:
        metrics["llm_retries"] = int(metrics.get("llm_retries") or 0) + retries
    elif "llm_retries" not in metrics:
        metrics["llm_retries"] = 0
    if fallbacks:
        metrics["llm_fallbacks"] = int(metrics.get("llm_fallbacks") or 0) + fallbacks
    elif "llm_fallbacks" not in metrics:
        metrics["llm_fallbacks"] = 0
    model = metadata.get("gateway_model") or metadata.get("model") or "unknown"
    model_usage = metrics.setdefault("model_usage", {})
    entry = model_usage.setdefault(
        str(model),
        {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "calls": 0},
    )
    if isinstance(usage, dict):
        for key, source in (
            ("prompt_tokens", "prompt_tokens"),
            ("completion_tokens", "completion_tokens"),
            ("cached_tokens", "cache_hit_tokens"),
        ):
            value = usage.get(source)
            if isinstance(value, int):
                entry[key] = int(entry.get(key) or 0) + value
    entry["calls"] = int(entry.get("calls") or 0) + 1
    # 仅在有重试/fallback 时写入明细键，保持旧数据与既有序列化形状兼容。
    if retries:
        entry["retries"] = int(entry.get("retries") or 0) + retries
    if fallbacks:
        entry["fallbacks"] = int(entry.get("fallbacks") or 0) + fallbacks


def _usage_delta(previous: dict[str, Any], current: dict[str, Any]) -> Usage:
    """计算单次模型调用相对上一次累计值的用量增量。"""

    def delta_int(key: str) -> int | None:
        if key not in current:
            return None
        return int(current.get(key) or 0) - int(previous.get(key) or 0)

    def delta_float(key: str) -> float | None:
        if key not in current:
            return None
        return float(current.get(key) or 0.0) - float(previous.get(key) or 0.0)

    prev_models = previous.get("model_usage") or {}
    cur_models = current.get("model_usage") or {}
    model_usage: dict[str, dict[str, int]] = {}
    if isinstance(cur_models, dict):
        for model, detail in cur_models.items():
            if not isinstance(detail, dict):
                continue
            prev_detail = prev_models.get(model) if isinstance(prev_models, dict) else None
            prev_detail = prev_detail if isinstance(prev_detail, dict) else {}
            delta_detail = {
                key: int(detail.get(key) or 0) - int(prev_detail.get(key) or 0)
                for key in ("prompt_tokens", "completion_tokens", "cached_tokens", "calls")
            }
            for key in ("retries", "fallbacks"):
                if key in detail or key in prev_detail:
                    delta_detail[key] = int(detail.get(key) or 0) - int(prev_detail.get(key) or 0)
            if any(delta_detail.values()):
                model_usage[str(model)] = delta_detail
    return Usage(
        prompt_tokens=delta_int("prompt_tokens"),
        completion_tokens=delta_int("completion_tokens"),
        total_tokens=delta_int("total_tokens"),
        latency_ms=delta_float("latency_ms"),
        llm_calls=int(current.get("llm_calls") or 0) - int(previous.get("llm_calls") or 0),
        cache_hit_tokens=delta_int("cache_hit_tokens"),
        cache_miss_tokens=delta_int("cache_miss_tokens"),
        cache_write_tokens=delta_int("cache_write_tokens"),
        model_usage=model_usage,
        llm_retries=int(current.get("llm_retries") or 0) - int(previous.get("llm_retries") or 0),
        llm_fallbacks=int(current.get("llm_fallbacks") or 0)
        - int(previous.get("llm_fallbacks") or 0),
    )


def _usage_from_state(state: AgentGraphState) -> Usage:
    metrics = state.get("metrics") or {}
    return Usage(
        prompt_tokens=metrics.get("prompt_tokens"),
        completion_tokens=metrics.get("completion_tokens"),
        total_tokens=metrics.get("total_tokens"),
        latency_ms=metrics.get("latency_ms"),
        llm_calls=int(metrics.get("llm_calls") or 0),
        cache_hit_tokens=metrics.get("cache_hit_tokens"),
        cache_miss_tokens=metrics.get("cache_miss_tokens"),
        cache_write_tokens=metrics.get("cache_write_tokens"),
        model_usage={
            str(name): {str(k): int(v) for k, v in detail.items()}
            for name, detail in (metrics.get("model_usage") or {}).items()
            if isinstance(detail, dict)
        },
        llm_retries=int(metrics.get("llm_retries") or 0),
        llm_fallbacks=int(metrics.get("llm_fallbacks") or 0),
    )


# ---------------------------------------------------------------------------
# 事件与取消
# ---------------------------------------------------------------------------


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def _emit(runtime: _GraphRuntime, event: Event) -> None:
    runtime.events.append(event)
    if runtime.event_sink is not None:
        await _maybe_await(runtime.event_sink(event))


async def _emit_extension(runtime: _GraphRuntime, kind: str, **payload: Any) -> None:
    """写入审批/压缩/memory 的预留扩展事件（默认不落库）。"""
    if runtime.extension_sink is None:
        return
    event = {
        "kind": kind,
        "session_id": runtime.ctx.session_id,
        "run_id": runtime.run_id,
        "agent": runtime.agent.name,
        "parent_run_id": runtime.parent_run_id,
        **payload,
    }
    await _maybe_await(runtime.extension_sink(event))


async def _consume_steering(
    runtime: _GraphRuntime, step: int
) -> list[tuple[Any, str, HumanMessage]]:
    """在指定模型步骤边界消费运行中补充要求，并记录 steering_applied 事件。"""
    hook = (runtime.ctx.extra or {}).get("steering_hook")
    if hook is None:
        return []
    try:
        rows = await _maybe_await(hook(step))
    except Exception:  # noqa: BLE001 - 补充要求读取失败不阻断主流程
        return []
    applied: list[tuple[Any, str, HumanMessage]] = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        steering_id = item.get("id")
        message = HumanMessage(
            content=f"用户补充要求（请结合已获得的结果重新决定下一步）：\n{content}",
            id=f"steering:{runtime.run_id}:{steering_id if steering_id is not None else uuid.uuid4().hex}",
        )
        applied.append((steering_id, content, message))
        await _emit_extension(
            runtime,
            "steering_applied",
            steering_id=steering_id,
            content=content,
            step=step,
        )
    return applied


async def _is_cancelled(runtime: _GraphRuntime) -> bool:
    check = runtime.cancel_check or runtime.ctx.cancel_check
    if check is None:
        return False
    result = check()
    if inspect.isawaitable(result):
        result = await result
    return bool(result)


async def _emit_error(runtime: _GraphRuntime, exc: BaseException) -> None:
    await _emit(
        runtime,
        ErrorEvent(
            session_id=runtime.ctx.session_id,
            run_id=runtime.run_id,
            agent=runtime.agent.name,
            parent_run_id=runtime.parent_run_id,
            error_kind=str(getattr(exc, "kind", "error")),
            message=str(exc)[:500],
        ),
    )


# ---------------------------------------------------------------------------
# 图构建
# ---------------------------------------------------------------------------


def _initial_state(messages: list[dict[str, Any]], runtime: _GraphRuntime) -> AgentGraphState:
    return {
        "messages": [_dict_to_message(row) for row in messages],
        "summary": {},
        "summary_version": 0,
        "memory": [],
        "memory_context_tokens": 0,
        "cancel_requested": False,
        "context_influenced": bool((runtime.ctx.extra or {}).get("context_influenced")),
        "run_id": runtime.run_id,
        "session_id": runtime.ctx.session_id,
        "agent": runtime.agent.name,
        "last_prompt_tokens": 0,
        "context_tokens": 0,
        "approval": None,
        "phase": "loop",
        "loop_iterations": 0,
        "step_count": 0,
        "pending_tool_calls": [],
        "metrics": {},
        "diagnostics": {},
        "executed_tools": [],
        "last_text": "",
        "reply": None,
        "stop_reason": None,
        "finished": False,
        "reasoning": "",
        "structured_output": None,
        "structured_output_error": None,
        "structured_retry_count": 0,
        "structured_retry_pending": False,
        "citation_sources": [],
        "citation_retry_count": 0,
        "citation_retry_pending": False,
        "citations": None,
        "output_safety": {},
    }


def _structured_retry_removals(run_id: str, count: int) -> list[RemoveMessage]:
    """构造需从图状态移除的结构化重试消息（无效尝试与纠正指令）。"""
    removals: list[RemoveMessage] = []
    for index in range(1, max(0, count) + 1):
        removals.append(RemoveMessage(id=f"structured-retry-assistant:{run_id}:{index}"))
        removals.append(RemoveMessage(id=f"structured-retry:{run_id}:{index}"))
    return removals


def _citation_retry_removals(run_id: str, count: int) -> list[RemoveMessage]:
    """构造需从图状态移除的引用重试尝试与纠正指令。"""
    removals: list[RemoveMessage] = []
    for index in range(1, max(0, count) + 1):
        removals.append(RemoveMessage(id=f"citation-retry-assistant:{run_id}:{index}"))
        removals.append(RemoveMessage(id=f"citation-retry:{run_id}:{index}"))
    return removals


def _output_config(runtime: _GraphRuntime) -> OutputSafetyConfig:
    if runtime.output_config is not None:
        return runtime.output_config
    return OutputSafetyConfig.from_settings(runtime.ctx.settings)


def _citation_source_dict(source: CitationSource) -> dict[str, Any]:
    return {
        "tool": source.tool,
        "index": source.index,
        "label": source.label,
        "filename": source.filename,
        "title": source.title,
        "url": source.url,
    }


def _citation_sources_from_state(state: AgentGraphState) -> list[CitationSource]:
    sources: list[CitationSource] = []
    for item in state.get("citation_sources") or []:
        if not isinstance(item, dict):
            continue
        sources.append(
            CitationSource(
                tool=str(item.get("tool") or ""),
                index=item.get("index") if isinstance(item.get("index"), int) else None,
                label=str(item.get("label") or ""),
                filename=item.get("filename") if isinstance(item.get("filename"), str) else None,
                title=item.get("title") if isinstance(item.get("title"), str) else None,
                url=item.get("url") if isinstance(item.get("url"), str) else None,
            )
        )
    return sources


def _citation_mode(runtime: _GraphRuntime) -> str:
    mode = str(getattr(runtime.ctx.settings, "citation_mode", "warn") or "warn").lower()
    return mode if mode in ("off", "warn", "strict") else "warn"


def _citation_required(runtime: _GraphRuntime, sources: list[CitationSource]) -> bool:
    extra = runtime.ctx.extra or {}
    override = extra.get("require_citations")
    if override is not None:
        return bool(override)
    if runtime.agent.require_citations:
        return True
    if bool(getattr(runtime.ctx.settings, "citation_require_for_tools", True)) and sources:
        return True
    return False


def _redact_observation(runtime: _GraphRuntime, observation: Observation) -> Observation:
    """可选：工具观察在进入模型上下文前脱敏（默认关闭）。"""
    config = _output_config(runtime)
    if not (config.enabled and config.redaction_enabled and config.redact_tool_observations):
        return observation
    if not observation.text and not observation.meta and observation.data is None:
        return observation
    redacted_text = redact_output(observation.text, config.redaction_categories)
    redacted_meta = (
        redact_data(observation.meta, config.redaction_categories)
        if observation.meta
        else observation.meta
    )
    redacted_data = (
        redact_data(observation.data, config.redaction_categories)
        if observation.data is not None
        else observation.data
    )
    if (
        not redacted_text.changed
        and redacted_meta == observation.meta
        and redacted_data == observation.data
    ):
        return observation
    update: dict[str, Any] = {
        "text": redacted_text.text,
        "data": redacted_data,
    }
    if isinstance(redacted_meta, dict):
        update["meta"] = redacted_meta
    return observation.model_copy(update=update)


async def _emit_assistant_message(
    runtime: _GraphRuntime,
    content: str,
    reasoning: str,
) -> None:
    await _emit(
        runtime,
        AssistantMessageEvent(
            session_id=runtime.ctx.session_id,
            run_id=runtime.run_id,
            agent=runtime.agent.name,
            parent_run_id=runtime.parent_run_id,
            content=content,
            reasoning=_redacted_event_reasoning(runtime, reasoning),
        ),
    )


def _redacted_event_reasoning(runtime: _GraphRuntime, reasoning: str) -> str:
    """事件里的思考内容先按旧凭据规则脱敏，再补 PII 脱敏。"""
    if not reasoning:
        return ""
    text = redact_secrets(reasoning)
    config = _output_config(runtime)
    if config.enabled and config.redaction_enabled:
        text = redact_output(text, config.redaction_categories).text
    return text


async def _sanitize_output(
    runtime: _GraphRuntime,
    text: str,
) -> tuple[str, dict[str, Any], list[Event]]:
    """对最终回复执行输出安全流水线，并构造对应事件（不写入事件流）。"""
    config = _output_config(runtime)
    if not config.enabled or not text:
        return text, {}, []
    result = await process_output(
        text,
        config,
        context={
            "session_id": runtime.ctx.session_id,
            "run_id": runtime.run_id,
            "agent": runtime.agent.name,
            "user_id": runtime.ctx.user_id,
        },
    )
    events: list[Event] = []
    if result.blocked:
        events.append(
            OutputBlockedEvent(
                session_id=runtime.ctx.session_id,
                run_id=runtime.run_id,
                agent=runtime.agent.name,
                parent_run_id=runtime.parent_run_id,
                action=result.action,
                reasons=list(result.reasons),
                categories=list(result.categories),
            )
        )
    elif result.redacted:
        events.append(
            OutputRedactedEvent(
                session_id=runtime.ctx.session_id,
                run_id=runtime.run_id,
                agent=runtime.agent.name,
                parent_run_id=runtime.parent_run_id,
                categories=list(result.categories),
                count=len(result.categories),
            )
        )
    return result.reply, dict(result.metadata), events


async def _emit_events(runtime: _GraphRuntime, events: Iterable[Event]) -> None:
    for event in events:
        await _emit(runtime, event)


def _citation_missing_event(
    runtime: _GraphRuntime,
    result: CitationCheckResult,
    *,
    retried: bool,
) -> CitationsMissingEvent:
    return CitationsMissingEvent(
        session_id=runtime.ctx.session_id,
        run_id=runtime.run_id,
        agent=runtime.agent.name,
        parent_run_id=runtime.parent_run_id,
        required=result.required,
        ok=result.ok,
        missing=list(result.missing),
        cited=list(result.cited),
        sources=len(result.sources),
        retried=retried,
    )


def _with_citation_retried(
    result: CitationCheckResult,
    *,
    retried: bool,
) -> CitationCheckResult:
    return CitationCheckResult(
        required=result.required,
        ok=result.ok,
        missing=list(result.missing),
        cited=list(result.cited),
        sources=list(result.sources),
        retried=retried,
    )


def _compile_graph(runtime: _GraphRuntime, checkpointer: Any | None):
    """按一次请求的依赖构建并编译状态图。

    重新恢复时用同一 builder 重新编译即可继续同一 thread；state 中不含
    请求级对象，checkpointer 只持久化 messages/summary/memory 等普通数据。
    """

    async def prepare_context(state: AgentGraphState) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if await _is_cancelled(runtime):
            updates.update(cancel_requested=True, stop_reason="cancelled")
        # memory/压缩的扩展点：后续任务通过 ctx.extra["prepare_context_hook"]
        # 注入检索或压缩结果，节点本身只负责合并状态。
        hook = (runtime.ctx.extra or {}).get("prepare_context_hook")
        if hook is not None:
            result = await _maybe_await(hook(state))
            if isinstance(result, dict):
                updates.update(result)
        return updates

    async def model_node(state: AgentGraphState) -> dict[str, Any]:
        if await _is_cancelled(runtime):
            return {"cancel_requested": True, "stop_reason": "cancelled"}
        guard = (runtime.ctx.extra or {}).get("quota_guard")
        if guard is not None and guard.exceeded():
            return {
                "stop_reason": "quota_exceeded",
                "reply": QUOTA_CAP_TEXT,
                "pending_tool_calls": [],
            }
        assert runtime.model is not None
        next_step = int(state.get("step_count") or 0) + 1
        applied_steering = await _consume_steering(runtime, next_step)
        steering_messages = [message for _, _, message in applied_steering]
        messages = list(state.get("messages") or [])
        if steering_messages:
            messages.extend(steering_messages)
        metrics_enabled = bool(getattr(runtime.ctx.settings, "metrics_enabled", True))
        provider = runtime.config.provider
        requested_model = runtime.config.model
        call_started = time.monotonic()
        stream_redactor = (
            build_streaming_redactor(_output_config(runtime))
            if runtime.token_sink is not None
            else None
        )
        with span(
            "llm.call",
            provider=provider,
            model=requested_model,
            stream=runtime.token_sink is not None,
            run_id=runtime.run_id,
            session_id=runtime.ctx.session_id,
            agent=runtime.agent.name,
        ) as llm_span:
            try:
                if runtime.token_sink is None:
                    message = await runtime.model.ainvoke(messages)
                else:
                    accumulated = None
                    async for chunk in runtime.model.astream(messages):
                        text = message_text(chunk)
                        if text:
                            if stream_redactor is not None:
                                cleaned = stream_redactor.feed(text)
                                if cleaned:
                                    await _maybe_await(
                                        runtime.token_sink(cleaned, runtime.agent.name)
                                    )
                            else:
                                await _maybe_await(runtime.token_sink(text, runtime.agent.name))
                        accumulated = chunk if accumulated is None else accumulated + chunk
                    if stream_redactor is not None:
                        tail = stream_redactor.flush()
                        if tail:
                            await _maybe_await(runtime.token_sink(tail, runtime.agent.name))
                    if accumulated is None:
                        message = AIMessage(content="")
                    else:
                        # 分片累加得到 AIMessageChunk；还原为与 ainvoke 等价的 AIMessage，
                        # 供后续 _assistant_tool_calls / 指标聚合沿用既有逻辑。
                        message = AIMessage(
                            content=message_text(accumulated),
                            tool_calls=list(accumulated.tool_calls or []),
                            additional_kwargs=dict(accumulated.additional_kwargs or {}),
                            usage_metadata=accumulated.usage_metadata,
                            response_metadata=dict(accumulated.response_metadata or {}),
                        )
            except BaseException:
                llm_span.set_attribute("ok", False)
                record_llm_call(
                    provider,
                    requested_model,
                    outcome="error",
                    duration_seconds=time.monotonic() - call_started,
                    enabled=metrics_enabled,
                )
                raise
            metadata = message.response_metadata or {}
            actual_model = str(
                metadata.get("gateway_model")
                or metadata.get("model")
                or requested_model
                or "unknown"
            )
            attempts_raw = metadata.get("gateway_attempts")
            fallback_raw = metadata.get("gateway_fallback_index")
            attempts = (
                int(attempts_raw)
                if isinstance(attempts_raw, int)
                and not isinstance(attempts_raw, bool)
                and attempts_raw > 0
                else 1
            )
            fallback_index = (
                int(fallback_raw)
                if isinstance(fallback_raw, int)
                and not isinstance(fallback_raw, bool)
                and fallback_raw >= 0
                else 0
            )
            usage = metadata.get("gateway_usage")
            usage_dict = usage if isinstance(usage, dict) else {}
            prompt_tokens = int(usage_dict.get("prompt_tokens") or 0)
            completion_tokens = int(usage_dict.get("completion_tokens") or 0)
            cached_tokens = int(usage_dict.get("cache_hit_tokens") or 0)
            call_duration = time.monotonic() - call_started
            llm_span.set_attribute("model", actual_model)
            if requested_model and requested_model != actual_model:
                llm_span.set_attribute("requested_model", requested_model)
            llm_span.set_attribute("attempts", attempts)
            llm_span.set_attribute("fallback_index", fallback_index)
            llm_span.set_attribute("prompt_tokens", prompt_tokens)
            llm_span.set_attribute("completion_tokens", completion_tokens)
            if cached_tokens:
                llm_span.set_attribute("cached_tokens", cached_tokens)
            llm_span.set_attribute("duration_ms", round(call_duration * 1000.0, 3))
            llm_span.set_attribute("ok", True)
            record_llm_call(
                provider,
                actual_model,
                outcome="ok",
                duration_seconds=call_duration,
                retries=max(0, attempts - 1),
                fallbacks=fallback_index,
                enabled=metrics_enabled,
            )
            record_tokens(
                provider,
                actual_model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cached_tokens=cached_tokens,
                enabled=metrics_enabled,
            )
        previous_metrics = dict(state.get("metrics") or {})
        metrics = dict(previous_metrics)
        _accumulate_message(metrics, message)
        if guard is not None:
            metadata = message.response_metadata or {}
            guard.consume(
                str(metadata.get("gateway_model") or runtime.config.model),
                runtime.config.provider,
                metadata.get("gateway_usage")
                if isinstance(metadata.get("gateway_usage"), dict)
                else {},
            )
        if runtime.usage_sink is not None:
            await _maybe_await(
                runtime.usage_sink(_usage_delta(previous_metrics, metrics), runtime.agent.name)
            )
        content = message_text(message)
        last_text = content or state.get("last_text", "")
        # 思考内容与正文严格分离：只累计模型元数据中的 reasoning，不混入 reply。
        reasoning = _append_reasoning(state.get("reasoning") or "", _message_reasoning(message))
        updates: dict[str, Any] = {
            "messages": [*steering_messages, message],
            "metrics": metrics,
            "last_text": last_text,
            "reasoning": reasoning,
            "step_count": next_step,
            "structured_retry_pending": False,
            "citation_retry_pending": False,
        }
        output_cfg = _output_config(runtime)
        # 流式运行期间客户端断开时，取消标记可能在本次模型调用进行中写入；
        # 模型返回后立刻收尾，避免继续执行工具或再发起后续模型调用。
        if await _is_cancelled(runtime):
            final_reply, safety_meta, safety_events = await _sanitize_output(runtime, last_text)
            await _emit_assistant_message(runtime, final_reply, reasoning)
            await _emit_events(runtime, safety_events)
            updates.update(
                cancel_requested=True,
                pending_tool_calls=[],
                reply=final_reply,
                stop_reason="cancelled",
                output_safety=safety_meta,
            )
            return updates
        usage = (message.response_metadata or {}).get("gateway_usage") or {}
        response_prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        if isinstance(response_prompt_tokens, int):
            updates["last_prompt_tokens"] = response_prompt_tokens
            updates["context_tokens"] = response_prompt_tokens
        tool_calls = _assistant_tool_calls(message)
        if tool_calls:
            event_content = content
            if output_cfg.enabled and output_cfg.redaction_enabled and content:
                event_content = redact_output(content, output_cfg.redaction_categories).text
            await _emit_assistant_message(runtime, event_content, reasoning)
            if state.get("phase") == "final":
                final_reply, safety_meta, safety_events = await _sanitize_output(
                    runtime, LOOP_CAP_TEXT
                )
                await _emit_events(runtime, safety_events)
                updates.update(
                    reply=final_reply,
                    stop_reason="loop_cap",
                    pending_tool_calls=[],
                    output_safety=safety_meta,
                )
                return updates
            iterations = int(state.get("loop_iterations") or 0) + 1
            updates.update(pending_tool_calls=tool_calls, loop_iterations=iterations)
            return updates
        if not tool_calls:
            schema = runtime.agent.response_schema
            if schema is not None:
                validation = validate_structured_output(content, schema)
                retry_count = int(state.get("structured_retry_count") or 0)
                if validation.valid:
                    final_reply, safety_meta, safety_events = await _sanitize_output(
                        runtime, content
                    )
                    if safety_meta.get("blocked"):
                        structured_value: Any | None = None
                    elif safety_meta.get("action") == "redact":
                        try:
                            structured_value = json.loads(final_reply)
                        except Exception:  # noqa: BLE001 - 回退为递归脱敏
                            structured_value = redact_data(
                                validation.data,
                                output_cfg.redaction_categories
                                if output_cfg.enabled and output_cfg.redaction_enabled
                                else (),
                            )
                    else:
                        structured_value = redact_data(
                            validation.data,
                            output_cfg.redaction_categories
                            if output_cfg.enabled and output_cfg.redaction_enabled
                            else (),
                        )
                    citations_payload: dict[str, Any] | None = None
                    citation_missing: CitationsMissingEvent | None = None
                    citation_mode = _citation_mode(runtime)
                    citation_sources = _citation_sources_from_state(state)
                    if citation_mode != "off" and (
                        _citation_required(runtime, citation_sources) or citation_sources
                    ):
                        required = _citation_required(runtime, citation_sources)
                        check_result = _with_citation_retried(
                            check_citations(final_reply, citation_sources, required=required),
                            retried=bool(int(state.get("citation_retry_count") or 0)),
                        )
                        citations_payload = check_result.to_dict()
                        if check_result.required and not check_result.ok:
                            citation_missing = _citation_missing_event(
                                runtime, check_result, retried=check_result.retried
                            )
                    removals = _structured_retry_removals(runtime.run_id, retry_count)
                    final_message = (
                        message.model_copy(update={"content": final_reply})
                        if final_reply != content
                        else message
                    )
                    await _emit_assistant_message(runtime, final_reply, reasoning)
                    await _emit_events(runtime, safety_events)
                    if citation_missing is not None:
                        await _emit(runtime, citation_missing)
                    update: dict[str, Any] = {
                        "messages": [*steering_messages, *removals, final_message],
                        "reply": final_reply,
                        "stop_reason": "completed",
                        "pending_tool_calls": [],
                        "structured_output": structured_value,
                        "structured_output_error": None,
                        "structured_retry_pending": False,
                        "output_safety": safety_meta,
                    }
                    if citations_payload is not None:
                        update["citations"] = citations_payload
                    updates.update(update)
                    return updates
                errors = list(validation.errors)
                event_content = content
                if output_cfg.enabled and output_cfg.redaction_enabled and content:
                    event_content = redact_output(content, output_cfg.redaction_categories).text
                await _emit_assistant_message(runtime, event_content, reasoning)
                if retry_count < runtime.agent.structured_retries:
                    retry_count += 1
                    invalid_attempt = message.model_copy(
                        update={"id": f"structured-retry-assistant:{runtime.run_id}:{retry_count}"}
                    )
                    correction = HumanMessage(
                        content=correction_instruction(errors, schema),
                        id=f"structured-retry:{runtime.run_id}:{retry_count}",
                    )
                    updates.update(
                        messages=[*steering_messages, invalid_attempt, correction],
                        pending_tool_calls=[],
                        structured_retry_count=retry_count,
                        structured_retry_pending=True,
                    )
                    return updates
                removals = _structured_retry_removals(runtime.run_id, retry_count)
                final_message = message.model_copy(
                    update={"content": STRUCTURED_OUTPUT_INVALID_TEXT}
                )
                updates.update(
                    messages=[*steering_messages, *removals, final_message],
                    reply=STRUCTURED_OUTPUT_INVALID_TEXT,
                    stop_reason="structured_output_invalid",
                    pending_tool_calls=[],
                    structured_output=None,
                    structured_output_error="；".join(errors),
                    structured_retry_pending=False,
                )
                return updates
            # 普通文本最终回复：先做引用校验（strict 可重试一次），再做输出安全。
            citation_mode = _citation_mode(runtime)
            citation_sources = _citation_sources_from_state(state)
            citation_result: CitationCheckResult | None = None
            citation_required = _citation_required(runtime, citation_sources)
            if citation_mode != "off" and (citation_required or citation_sources):
                citation_result = check_citations(
                    content, citation_sources, required=citation_required
                )
            citation_retry_count = int(state.get("citation_retry_count") or 0)
            citation_retries = max(
                0, int(getattr(runtime.ctx.settings, "citation_retries", 1) or 0)
            )
            if (
                citation_result is not None
                and citation_result.required
                and not citation_result.ok
                and citation_mode == "strict"
                and citation_sources
                and citation_retry_count < citation_retries
            ):
                event_content = content
                if output_cfg.enabled and output_cfg.redaction_enabled and content:
                    event_content = redact_output(content, output_cfg.redaction_categories).text
                await _emit_assistant_message(runtime, event_content, reasoning)
                next_retry = citation_retry_count + 1
                invalid_attempt = message.model_copy(
                    update={"id": f"citation-retry-assistant:{runtime.run_id}:{next_retry}"}
                )
                correction = HumanMessage(
                    content=citation_correction_instruction(citation_sources),
                    id=f"citation-retry:{runtime.run_id}:{next_retry}",
                )
                updates.update(
                    messages=[*steering_messages, invalid_attempt, correction],
                    pending_tool_calls=[],
                    citation_retry_count=next_retry,
                    citation_retry_pending=True,
                )
                return updates
            retried = citation_retry_count > 0
            reply_source = content
            citation_missing_event: CitationsMissingEvent | None = None
            if citation_result is not None:
                citation_result = _with_citation_retried(citation_result, retried=retried)
                if citation_result.required and not citation_result.ok:
                    if citation_mode == "strict":
                        reply_source = content + CITATIONS_MISSING_WARNING
                    citation_missing_event = _citation_missing_event(
                        runtime, citation_result, retried=retried
                    )
            final_reply, safety_meta, safety_events = await _sanitize_output(runtime, reply_source)
            await _emit_assistant_message(runtime, final_reply, reasoning)
            await _emit_events(runtime, safety_events)
            if citation_missing_event is not None:
                await _emit(runtime, citation_missing_event)
            removals = (
                _citation_retry_removals(runtime.run_id, citation_retry_count) if retried else []
            )
            final_message = (
                message.model_copy(update={"content": final_reply})
                if final_reply != content
                else message
            )
            if removals or final_message is not message:
                updates["messages"] = [*steering_messages, *removals, final_message]
            updates.update(
                messages=updates["messages"],
                reply=final_reply,
                stop_reason="completed",
                pending_tool_calls=[],
                citation_retry_pending=False,
                output_safety=safety_meta,
            )
            if citation_result is not None:
                updates["citations"] = citation_result.to_dict()
            return updates
        return updates

    async def begin_final(state: AgentGraphState) -> dict[str, Any]:
        return {"phase": "final"}

    async def execute_tools(state: AgentGraphState) -> dict[str, Any]:
        pending = list(state.get("pending_tool_calls") or [])
        if not pending:
            return {}
        if await _is_cancelled(runtime):
            return {"cancel_requested": True, "stop_reason": "cancelled"}
        upcoming_step = int(state.get("step_count") or 0) + 1
        applied_steering = await _consume_steering(runtime, upcoming_step)
        if applied_steering:
            # 旧计划里尚未启动的调用先停下，把补充要求交给模型重新规划。
            return {
                "messages": [message for _, _, message in applied_steering],
                "pending_tool_calls": [],
            }
        if len(pending) > 1 and _batch_can_parallelize(runtime, state, pending):
            return await _execute_parallel_batch(runtime, state, pending)
        batch_started = time.monotonic()

        call = pending[0]
        remaining = pending[1:]
        name = str(call.get("name", ""))
        arguments = call.get("arguments")
        call_id = str(call.get("id", ""))
        spec = runtime.spec_by_name.get(name)
        policy = runtime.agent.approval

        observation: Observation
        executed_name: str | None = None
        cancel = False
        context_influenced = bool(state.get("context_influenced"))
        metrics_enabled = bool(getattr(runtime.ctx.settings, "metrics_enabled", True))
        sink = evaluate_sink(
            name,
            arguments,
            context_influenced=context_influenced,
            trust=(spec.result_trust if spec is not None else "unknown"),
            settings=runtime.ctx.settings,
        )

        async def execute_observed(
            action: Callable[[], Awaitable[tuple[Observation, str | None]]],
            *,
            approval_required: bool,
            blocked: bool,
        ) -> tuple[Observation, str | None]:
            started = time.monotonic()
            try:
                with span(
                    "tool.execute",
                    tool=name,
                    run_id=runtime.run_id,
                    session_id=runtime.ctx.session_id,
                    agent=runtime.agent.name,
                    approval_required=approval_required,
                    blocked=blocked,
                ) as tool_span:
                    result_observation, result_executed = await action()
                    result_observation = _redact_observation(runtime, result_observation)
                    duration_ms = max(0.0, (time.monotonic() - started) * 1000.0)
                    tool_span.set_attribute("ok", result_observation.ok)
                    tool_span.set_attribute("duration_ms", round(duration_ms, 3))
                    await _emit_tool_events(
                        runtime,
                        name,
                        arguments,
                        call_id,
                        result_observation,
                        duration_ms=duration_ms,
                        tool_version=spec.version if spec is not None else None,
                    )
                    record_tool_call(
                        name,
                        ok=result_observation.ok,
                        duration_seconds=duration_ms / 1000.0,
                        enabled=metrics_enabled,
                    )
                    return result_observation, result_executed
            except BaseException:
                record_tool_call(
                    name,
                    ok=False,
                    duration_seconds=max(0.0, time.monotonic() - started),
                    enabled=metrics_enabled,
                )
                raise

        if sink.blocked:
            block_reason = sink.reason or "命中安全策略"
            blocked_observation = Observation(ok=False, text=f"已阻断该操作：{block_reason}")

            async def blocked_action() -> tuple[Observation, str | None]:
                return blocked_observation, None

            observation, executed_name = await execute_observed(
                blocked_action,
                approval_required=False,
                blocked=True,
            )
        else:
            # 未知工具不会执行，无需审批；直接走“未知工具”观察。
            floor_enabled = bool(
                getattr(runtime.ctx.settings, "prompt_security_approval_floor", True)
                and getattr(runtime.ctx.settings, "prompt_security_enabled", True)
            )
            approval_floor = floor_enabled and context_influenced and is_high_risk_tool(name)
            needs_approval = spec is not None and (
                policy.requires(name, destructive=bool(spec.destructive))
                or approval_floor
                or sink.requires_approval
            )
            if needs_approval:
                max_chars = int(
                    getattr(runtime.ctx.settings, "approval_detail_max_chars", 8192) or 8192
                )
                payload = {
                    "tool": name,
                    "arguments_summary": summarize_arguments(arguments),
                    "detail": build_approval_detail(name, arguments, max_chars=max_chars),
                    "influenced_by_untrusted": context_influenced,
                    "risk_level": sink.risk_level,
                    "risk_reason": sink.reason,
                    "sink_decision": sink.decision,
                    "run_id": runtime.run_id,
                }
                # approval_requested 由检测到 Interrupt 的应用层写入（D3）；节点在
                # 恢复时会从头重跑，不能在这里发，否则会重复。
                decision = _normalize_decision(interrupt(payload))
                await _emit_extension(
                    runtime,
                    EXTENSION_APPROVAL_RESOLVED,
                    tool=name,
                    decision=decision["decision"],
                    reason=decision["reason"],
                )
                if decision["decision"] in ("reject", "rejected", "deny", "denied"):
                    reason = decision["reason"]
                    rejected_observation = Observation(
                        ok=False,
                        text="用户拒绝了该操作" + (f"：{reason}" if reason else ""),
                    )

                    async def rejected_action() -> tuple[Observation, str | None]:
                        return rejected_observation, None

                    observation, executed_name = await execute_observed(
                        rejected_action,
                        approval_required=True,
                        blocked=False,
                    )
                elif decision["decision"] in ("cancel", "cancelled", "canceled"):
                    cancelled_observation = Observation(ok=False, text="用户取消了该操作")

                    async def cancelled_action() -> tuple[Observation, str | None]:
                        return cancelled_observation, None

                    observation, executed_name = await execute_observed(
                        cancelled_action,
                        approval_required=True,
                        blocked=False,
                    )
                    cancel = True
                else:

                    async def approved_action() -> tuple[Observation, str | None]:
                        # 需要审批的调用不读取/写入只读结果缓存；幂等重放仍可用。
                        return await _run_tool(runtime, name, arguments, call_id, use_cache=False)

                    observation, executed_name = await execute_observed(
                        approved_action,
                        approval_required=True,
                        blocked=False,
                    )
            else:

                async def direct_action() -> tuple[Observation, str | None]:
                    return await _run_tool(runtime, name, arguments, call_id)

                observation, executed_name = await execute_observed(
                    direct_action,
                    approval_required=False,
                    blocked=False,
                )

        if observation.trust in ("untrusted", "derived"):
            context_influenced = True

        executed = list(state.get("executed_tools") or [])
        if executed_name is not None:
            executed.append(executed_name)
        tool_message = ToolMessage(
            content=observation.text,
            tool_call_id=call_id,
            name=name or None,
        )
        diagnostics = _tool_diagnostics(
            state,
            mode="sequential",
            count=1,
            duration_ms=max(0.0, (time.monotonic() - batch_started) * 1000.0),
            observations=[observation],
        )
        record_tool_batch(
            "sequential",
            max(0.0, time.monotonic() - batch_started),
            size=1,
            enabled=metrics_enabled,
        )
        updates: dict[str, Any] = {
            "messages": [tool_message],
            "pending_tool_calls": remaining,
            "executed_tools": executed,
            "context_influenced": context_influenced,
            "approval": None,
            "diagnostics": diagnostics,
        }
        new_sources = extract_citation_sources(name, observation)
        if new_sources:
            existing_sources = list(state.get("citation_sources") or [])
            existing_sources.extend(_citation_source_dict(item) for item in new_sources)
            updates["citation_sources"] = existing_sources
        if cancel:
            updates.update(cancel_requested=True, stop_reason="cancelled", pending_tool_calls=[])
        return updates

    async def finish_node(state: AgentGraphState) -> dict[str, Any]:
        stop_reason = state.get("stop_reason") or "completed"
        reply = state.get("reply")
        if reply is None:
            reply = state.get("last_text") or ""
        metrics = _usage_from_state(state)
        await _emit(
            runtime,
            FinishEvent(
                session_id=runtime.ctx.session_id,
                run_id=runtime.run_id,
                agent=runtime.agent.name,
                parent_run_id=runtime.parent_run_id,
                stop_reason=stop_reason,  # type: ignore[arg-type]
                usage=metrics,
            ),
        )
        return {
            "reply": reply,
            "stop_reason": stop_reason,
            "finished": True,
            "pending_tool_calls": [],
        }

    def route_after_prepare(state: AgentGraphState) -> str:
        return "finish" if state.get("cancel_requested") else "model"

    def route_after_model(state: AgentGraphState) -> str:
        if state.get("stop_reason"):
            return "finish"
        if state.get("structured_retry_pending"):
            return "model"
        if state.get("citation_retry_pending"):
            return "model"
        return "execute_tools" if state.get("pending_tool_calls") else "finish"

    def route_after_tools(state: AgentGraphState) -> str:
        if state.get("cancel_requested") or state.get("stop_reason") == "cancelled":
            return "finish"
        if state.get("pending_tool_calls"):
            return "execute_tools"
        if int(state.get("loop_iterations") or 0) >= runtime.agent.max_loops:
            return "begin_final"
        return "model"

    builder = StateGraph(AgentGraphState)
    builder.add_node("prepare_context", prepare_context)
    builder.add_node("model", model_node)
    builder.add_node("execute_tools", execute_tools)
    builder.add_node("begin_final", begin_final)
    builder.add_node("finish", finish_node)
    builder.add_edge(START, "prepare_context")
    builder.add_conditional_edges(
        "prepare_context", route_after_prepare, {"model": "model", "finish": "finish"}
    )
    builder.add_conditional_edges(
        "model",
        route_after_model,
        {"execute_tools": "execute_tools", "model": "model", "finish": "finish"},
    )
    builder.add_conditional_edges(
        "execute_tools",
        route_after_tools,
        {
            "execute_tools": "execute_tools",
            "model": "model",
            "begin_final": "begin_final",
            "finish": "finish",
        },
    )
    builder.add_edge("begin_final", "model")
    builder.add_edge("finish", END)
    if checkpointer is not None:
        return builder.compile(checkpointer=checkpointer)
    return builder.compile()


async def _emit_tool_events(
    runtime: _GraphRuntime,
    name: str,
    arguments: Any,
    call_id: str,
    observation: Observation,
    *,
    duration_ms: float | None = None,
    tool_version: str | None = None,
) -> None:
    call_meta: dict[str, Any] = {}
    result_meta = dict(observation.meta)
    if tool_version:
        call_meta["tool_version"] = tool_version
        result_meta.setdefault("tool_version", tool_version)
    await _emit(
        runtime,
        ToolCallEvent(
            session_id=runtime.ctx.session_id,
            run_id=runtime.run_id,
            agent=runtime.agent.name,
            parent_run_id=runtime.parent_run_id,
            tool_name=name,
            arguments=arguments if isinstance(arguments, dict) else {},
            tool_call_id=call_id,
            meta=call_meta,
        ),
    )
    await _emit(
        runtime,
        ToolResultEvent(
            session_id=runtime.ctx.session_id,
            run_id=runtime.run_id,
            agent=runtime.agent.name,
            parent_run_id=runtime.parent_run_id,
            tool_name=name,
            tool_call_id=call_id,
            ok=observation.ok,
            text=observation.text,
            meta=result_meta,
            source=observation.source,
            trust=observation.trust,
            duration_ms=(round(float(duration_ms), 3) if duration_ms is not None else None),
        ),
    )


async def _run_tool(
    runtime: _GraphRuntime,
    name: str,
    arguments: Any,
    call_id: str,
    *,
    use_cache: bool = True,
) -> tuple[Observation, str | None]:
    """执行单个工具；事件由外层观测包装统一发出。"""
    executed_name: str | None = None
    if runtime.resolved is not None and runtime.resolved.has(name) and isinstance(arguments, dict):
        executed_name = name
        observation = await runtime.resolved.execute(
            name, arguments, runtime.ctx, use_cache=use_cache
        )
    else:
        # 未知工具与非法参数都回“未知工具”，让模型自纠。
        observation = Observation(ok=False, text=f"未知工具: {name}")
    return observation, executed_name


def _batch_can_parallelize(
    runtime: _GraphRuntime,
    state: AgentGraphState,
    pending: list[dict[str, Any]],
) -> bool:
    """仅当批内每个调用都无需审批/阻断且只读时允许并发。"""
    if runtime.resolved is None or runtime.agent.approval.mode == "all":
        return False
    context_influenced = bool(state.get("context_influenced"))
    floor_enabled = bool(
        getattr(runtime.ctx.settings, "prompt_security_approval_floor", True)
        and getattr(runtime.ctx.settings, "prompt_security_enabled", True)
    )
    policy = runtime.agent.approval
    for call in pending:
        if not isinstance(call, dict):
            return False
        name = str(call.get("name", ""))
        arguments = call.get("arguments")
        if not isinstance(arguments, dict):
            return False
        spec = runtime.spec_by_name.get(name)
        if spec is None or not runtime.resolved.has(name):
            return False
        if name in {"delegate", "handoff"}:
            return False
        if spec.destructive or is_write_tool(name) or not is_read_only_tool(spec):
            return False
        if policy.requires(name, destructive=bool(spec.destructive)):
            return False
        if floor_enabled and context_influenced and is_high_risk_tool(name):
            return False
        sink = evaluate_sink(
            name,
            arguments,
            context_influenced=context_influenced,
            trust=spec.result_trust,
            settings=runtime.ctx.settings,
        )
        if sink.decision != "allow":
            return False
    return True


def _tool_diagnostics(
    state: AgentGraphState,
    *,
    mode: str,
    count: int,
    duration_ms: float,
    observations: Iterable[Observation],
) -> dict[str, Any]:
    diagnostics = dict(state.get("diagnostics") or {})
    info = dict(diagnostics.get("tool_execution") or {})
    info[f"{mode}_batches"] = int(info.get(f"{mode}_batches") or 0) + 1
    info[f"{mode}_calls"] = int(info.get(f"{mode}_calls") or 0) + count
    info["last_batch_duration_ms"] = round(max(0.0, duration_ms), 3)
    for observation in observations:
        meta = observation.meta
        if meta.get("cache_hit"):
            info["cache_hits"] = int(info.get("cache_hits") or 0) + 1
        if meta.get("idempotent_replay"):
            info["idempotent_replays"] = int(info.get("idempotent_replays") or 0) + 1
        if meta.get("error_kind") == "timeout":
            info["timeouts"] = int(info.get("timeouts") or 0) + 1
        retries = meta.get("retries")
        if isinstance(retries, int) and retries > 0:
            info["retries"] = int(info.get("retries") or 0) + retries
    diagnostics["tool_execution"] = info
    return diagnostics


async def _execute_parallel_batch(
    runtime: _GraphRuntime,
    state: AgentGraphState,
    pending: list[dict[str, Any]],
) -> dict[str, Any]:
    """并发执行只读且无需审批的整批工具，结果/事件按原始调用顺序输出。"""
    metrics_enabled = bool(getattr(runtime.ctx.settings, "metrics_enabled", True))
    batch_started = time.monotonic()

    async def run_one(
        call: dict[str, Any],
    ) -> tuple[dict[str, Any], Observation, str | None, float]:
        name = str(call.get("name", ""))
        arguments = call.get("arguments")
        call_id = str(call.get("id", ""))
        started = time.monotonic()
        try:
            with span(
                "tool.execute",
                tool=name,
                run_id=runtime.run_id,
                session_id=runtime.ctx.session_id,
                agent=runtime.agent.name,
                approval_required=False,
                blocked=False,
                parallel=True,
            ) as tool_span:
                observation, executed_name = await _run_tool(runtime, name, arguments, call_id)
                duration_ms = max(0.0, (time.monotonic() - started) * 1000.0)
                tool_span.set_attribute("ok", observation.ok)
                tool_span.set_attribute("duration_ms", round(duration_ms, 3))
                return call, observation, executed_name, duration_ms
        except BaseException:
            record_tool_call(
                name,
                ok=False,
                duration_seconds=max(0.0, time.monotonic() - started),
                enabled=metrics_enabled,
            )
            raise

    tasks = [asyncio.create_task(run_one(call)) for call in pending]
    try:
        results = await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    executed = list(state.get("executed_tools") or [])
    context_influenced = bool(state.get("context_influenced"))
    messages: list[ToolMessage] = []
    observations: list[Observation] = []
    for call, observation, executed_name, duration_ms in results:
        name = str(call.get("name", ""))
        arguments = call.get("arguments")
        call_id = str(call.get("id", ""))
        spec = runtime.spec_by_name.get(name)
        if observation.meta.get("parallel_batch") is None:
            observation = observation.model_copy(
                update={
                    "meta": {
                        **observation.meta,
                        "parallel_batch": len(pending),
                    }
                }
            )
        observations.append(observation)
        await _emit_tool_events(
            runtime,
            name,
            arguments,
            call_id,
            observation,
            duration_ms=duration_ms,
            tool_version=spec.version if spec is not None else None,
        )
        record_tool_call(
            name,
            ok=observation.ok,
            duration_seconds=duration_ms / 1000.0,
            enabled=metrics_enabled,
        )
        if observation.trust in ("untrusted", "derived"):
            context_influenced = True
        if executed_name is not None:
            executed.append(executed_name)
        messages.append(
            ToolMessage(
                content=observation.text,
                tool_call_id=call_id,
                name=name or None,
            )
        )
    elapsed = max(0.0, time.monotonic() - batch_started)
    record_tool_batch("parallel", elapsed, size=len(pending), enabled=metrics_enabled)
    diagnostics = _tool_diagnostics(
        state,
        mode="parallel",
        count=len(pending),
        duration_ms=elapsed * 1000.0,
        observations=observations,
    )
    return {
        "messages": messages,
        "pending_tool_calls": [],
        "executed_tools": executed,
        "context_influenced": context_influenced,
        "approval": None,
        "diagnostics": diagnostics,
    }


# ---------------------------------------------------------------------------
# 运行时装配
# ---------------------------------------------------------------------------


def _make_runtime(
    agent: AgentSpec,
    gateway: LLMGateway,
    config: LLMConfig,
    ctx: ToolContext,
    *,
    event_sink: Callable[[Event], Awaitable[None] | None] | None,
    cancel_check: Callable[[], bool | Awaitable[bool]] | None,
    run_id: str,
    parent_run_id: str | None,
    token_sink: TokenSink | None = None,
    reasoning_sink: ReasoningSink | None = None,
    usage_sink: UsageSink | None = None,
) -> _GraphRuntime:
    extra = ctx.extra or {}
    effective_config = config
    if (
        agent.response_schema is not None
        and config.supports_response_format
        and config.response_format is None
    ):
        effective_config = replace(
            config, response_format=openai_response_format(agent.response_schema)
        )
    return _GraphRuntime(
        agent=agent,
        gateway=gateway,
        config=effective_config,
        ctx=ctx,
        event_sink=event_sink,
        cancel_check=cancel_check,
        run_id=run_id,
        parent_run_id=parent_run_id,
        token_sink=token_sink,
        reasoning_sink=reasoning_sink,
        usage_sink=usage_sink,
        extension_sink=extra.get("event_extension_sink"),
        output_config=OutputSafetyConfig.from_settings(ctx.settings),
    )


def _stable_prefix_signature(
    agent: AgentSpec,
    resolved: ResolvedTools,
    config: LLMConfig,
) -> str:
    """计算稳定前缀摘要：工具定义 + 静态 system prompt + 模型/供应商。

    只用于跨运行比较缓存重置原因，不持久化提示词正文；工具定义已经按名称
    排序，序列化使用稳定 key，保证相同输入得到相同摘要。
    """
    payload = {
        "tools": resolved.openai_definitions(),
        "system": agent.system_prompt,
        "model": config.model,
        "provider": config.provider,
    }
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


async def _prepare_runtime(runtime: _GraphRuntime) -> None:
    runtime.resolved = await resolve_tools(runtime.agent.tools, runtime.ctx)
    runtime.spec_by_name = {spec.name: spec for spec in runtime.resolved.specs}
    adapter_sink = None
    sink = runtime.reasoning_sink
    if sink is not None:
        # 适配器的 sink 只看到增量文本；agent 名称由当前运行时补上，
        # 编排场景下子 agent 的增量因此能标注正确来源。
        async def forward_reasoning(text: str) -> None:
            await _maybe_await(sink(text, runtime.agent.name))

        adapter_sink = forward_reasoning

    runtime.model = build_llm_gateway_model(
        runtime.gateway,
        runtime.config,
        runtime.resolved.openai_definitions() or None,
        reasoning_sink=adapter_sink,
    )
    runtime.prefix_signature = _stable_prefix_signature(
        runtime.agent, runtime.resolved, runtime.config
    )


def _resolve_checkpointer(ctx: ToolContext, checkpointer: Any | None) -> Any | None:
    if checkpointer is not None:
        return checkpointer
    return (ctx.app_config or {}).get("LANGGRAPH_CHECKPOINTER")


def _run_config(runtime: _GraphRuntime, thread_id: str) -> RunnableConfig:
    return {
        "configurable": {"thread_id": thread_id},
        # 一次工具调用一个 super-step；预留足够余量避免图递归上限误伤。
        "recursion_limit": max(25, runtime.agent.max_loops * 8 + 10),
    }


def _extract_interrupts(state: Any) -> list[dict[str, Any]]:
    if not isinstance(state, dict):
        return []
    raw = state.get("__interrupt__") or []
    interrupts: list[dict[str, Any]] = []
    for item in raw:
        interrupts.append(
            {
                "id": getattr(item, "id", None),
                "value": getattr(item, "value", item),
            }
        )
    return interrupts


def _to_agent_result(state: AgentGraphState, runtime: _GraphRuntime) -> AgentResult:
    reply = state.get("reply")
    if reply is None:
        reply = state.get("last_text") or ""
    diagnostics = dict(state.get("diagnostics") or {})
    if runtime.prefix_signature:
        diagnostics.setdefault("prefix_signature", runtime.prefix_signature)
    diagnostics.setdefault("model", runtime.config.model)
    diagnostics.setdefault("provider", runtime.config.provider)
    structured_error = state.get("structured_output_error")
    if structured_error:
        diagnostics["structured_output_error"] = structured_error
    if state.get("structured_retry_count"):
        diagnostics["structured_retry_count"] = int(state.get("structured_retry_count") or 0)
    safety_meta = state.get("output_safety")
    if safety_meta:
        diagnostics["output_safety"] = dict(safety_meta)
    citations_meta = state.get("citations")
    if citations_meta:
        diagnostics["citations"] = dict(citations_meta)
    return AgentResult(
        reply=reply,
        reasoning=state.get("reasoning") or "",
        executed_tools=list(state.get("executed_tools") or []),
        events=list(runtime.events),
        stop_reason=state.get("stop_reason") or "completed",  # type: ignore[arg-type]
        metrics=_usage_from_state(state),
        diagnostics=diagnostics,
        structured_output=state.get("structured_output"),
    )


def _run_span_attributes(
    agent: AgentSpec,
    config: LLMConfig,
    ctx: ToolContext,
    run_id: str,
    parent_run_id: str | None = None,
    *,
    resumed: bool = False,
) -> dict[str, Any]:
    attributes: dict[str, Any] = {
        "agent": agent.name,
        "agent.name": agent.name,
        "run_id": run_id,
        "session_id": ctx.session_id,
        "model": config.model,
        "user_id": ctx.user_id,
    }
    if parent_run_id:
        attributes["parent_run_id"] = parent_run_id
    if resumed:
        attributes["resumed"] = True
    return attributes


def _usage_token_total(usage: Usage) -> int:
    if isinstance(usage.total_tokens, int):
        return usage.total_tokens
    return int(usage.prompt_tokens or 0) + int(usage.completion_tokens or 0)


def _annotate_run_span(run_span: Any, result: AgentResult) -> None:
    run_span.set_attribute("stop_reason", result.stop_reason)
    run_span.set_attribute("llm_calls", result.metrics.llm_calls)
    run_span.set_attribute("tokens", _usage_token_total(result.metrics))
    run_span.set_attribute("ok", result.stop_reason == "completed")
    run_span.set_attribute("llm_retries", result.metrics.llm_retries)
    run_span.set_attribute("llm_fallbacks", result.metrics.llm_fallbacks)


async def run(
    agent: AgentSpec,
    messages: list[dict[str, Any]],
    gateway: LLMGateway,
    config: LLMConfig,
    ctx: ToolContext,
    *,
    event_sink: Callable[[Event], Awaitable[None] | None] | None = None,
    cancel_check: Callable[[], bool | Awaitable[bool]] | None = None,
    run_id: str | None = None,
    parent_run_id: str | None = None,
    checkpointer: Any | None = None,
    thread_id: str | None = None,
    input_state: dict[str, Any] | None = None,
    token_sink: TokenSink | None = None,
    reasoning_sink: ReasoningSink | None = None,
    usage_sink: UsageSink | None = None,
) -> AgentResult:
    """执行一次 agent 运行并记录 ``agent.run`` span 与运行指标。"""
    effective_run_id = run_id or str(uuid.uuid4())
    started = time.monotonic()
    metrics_enabled = bool(getattr(ctx.settings, "metrics_enabled", True))
    attributes = _run_span_attributes(agent, config, ctx, effective_run_id, parent_run_id)
    with span(
        "agent.run",
        attributes=attributes,
        ignore_exceptions=(AgentInterrupted, asyncio.CancelledError),
    ) as run_span:
        try:
            result = await _run_impl(
                agent,
                messages,
                gateway,
                config,
                ctx,
                event_sink=event_sink,
                cancel_check=cancel_check,
                run_id=effective_run_id,
                parent_run_id=parent_run_id,
                checkpointer=checkpointer,
                thread_id=thread_id,
                input_state=input_state,
                token_sink=token_sink,
                reasoning_sink=reasoning_sink,
                usage_sink=usage_sink,
            )
        except AgentInterrupted:
            run_span.set_attribute("approval_required", True)
            raise
        except asyncio.CancelledError:
            run_span.set_attribute("stop_reason", "cancelled")
            record_run(
                agent.name,
                "cancelled",
                time.monotonic() - started,
                enabled=metrics_enabled,
            )
            raise
        except BaseException:
            run_span.set_attribute("stop_reason", "error")
            record_run(
                agent.name,
                "error",
                time.monotonic() - started,
                enabled=metrics_enabled,
            )
            raise
        else:
            _annotate_run_span(run_span, result)
            record_run(
                agent.name,
                result.stop_reason,
                time.monotonic() - started,
                enabled=metrics_enabled,
            )
            return result


async def _run_impl(
    agent: AgentSpec,
    messages: list[dict[str, Any]],
    gateway: LLMGateway,
    config: LLMConfig,
    ctx: ToolContext,
    *,
    event_sink: Callable[[Event], Awaitable[None] | None] | None = None,
    cancel_check: Callable[[], bool | Awaitable[bool]] | None = None,
    run_id: str | None = None,
    parent_run_id: str | None = None,
    checkpointer: Any | None = None,
    thread_id: str | None = None,
    input_state: dict[str, Any] | None = None,
    token_sink: TokenSink | None = None,
    reasoning_sink: ReasoningSink | None = None,
    usage_sink: UsageSink | None = None,
) -> AgentResult:
    """异步执行一次 agent 运行。

    messages 首条应是 system，末条是本次用户消息。需要审批时抛出
    :class:`AgentInterrupted`（图状态已写入 checkpointer），调用方用
    :func:`resume` 恢复。checkpointer 未显式传入时读取
    ``ctx.app_config["LANGGRAPH_CHECKPOINTER"]``。

    ``input_state`` 供同一 thread 的后续轮次使用：只传增量状态（新用户消息、
    运行元数据），由 LangGraph 的 add_messages reducer 合并到既有 checkpoint，
    避免把完整历史重复追加。
    """
    run_id = run_id or str(uuid.uuid4())
    runtime = _make_runtime(
        agent,
        gateway,
        config,
        ctx,
        event_sink=event_sink,
        cancel_check=cancel_check,
        run_id=run_id,
        parent_run_id=parent_run_id,
        token_sink=token_sink,
        reasoning_sink=reasoning_sink,
        usage_sink=usage_sink,
    )
    try:
        last = messages[-1] if messages else None
        if last and last.get("role") == "user":
            await _emit(
                runtime,
                UserMessageEvent(
                    session_id=ctx.session_id,
                    run_id=run_id,
                    agent=agent.name,
                    parent_run_id=parent_run_id,
                    content=content_to_text(last.get("content", "")),
                ),
            )
        if await _is_cancelled(runtime):
            await _emit(
                runtime,
                FinishEvent(
                    session_id=ctx.session_id,
                    run_id=run_id,
                    agent=agent.name,
                    parent_run_id=parent_run_id,
                    stop_reason="cancelled",
                ),
            )
            return AgentResult(
                reply="",
                events=list(runtime.events),
                stop_reason="cancelled",
            )

        await _prepare_runtime(runtime)
        saver = _resolve_checkpointer(ctx, checkpointer)
        effective_thread = thread_id or (ctx.extra or {}).get("langgraph_thread_id") or run_id
        graph = _compile_graph(runtime, saver)
        start_state = (
            cast(AgentGraphState, input_state)
            if input_state is not None
            else _initial_state(messages, runtime)
        )
        state = cast(
            AgentGraphState,
            await graph.ainvoke(start_state, _run_config(runtime, effective_thread)),
        )
        interrupts = _extract_interrupts(state)
        if interrupts:
            raise AgentInterrupted(
                run_id=run_id,
                session_id=ctx.session_id,
                interrupts=interrupts,
                state=cast(dict[str, Any], state),
                events=runtime.events,
                thread_id=effective_thread,
            )
        return _to_agent_result(state, runtime)
    except AgentInterrupted:
        raise
    except Exception as exc:
        await _emit_error(runtime, exc)
        raise


async def resume(
    agent: AgentSpec,
    gateway: LLMGateway,
    config: LLMConfig,
    ctx: ToolContext,
    resume_value: Any,
    *,
    event_sink: Callable[[Event], Awaitable[None] | None] | None = None,
    cancel_check: Callable[[], bool | Awaitable[bool]] | None = None,
    run_id: str | None = None,
    parent_run_id: str | None = None,
    checkpointer: Any | None = None,
    thread_id: str | None = None,
    reasoning_sink: ReasoningSink | None = None,
    usage_sink: UsageSink | None = None,
) -> AgentResult:
    """恢复暂停的 agent 运行并记录 ``agent.run`` span 与运行指标。"""
    span_run_id = (
        run_id
        or cast(str, thread_id or (ctx.extra or {}).get("langgraph_thread_id") or "")
        or "unknown"
    )
    started = time.monotonic()
    metrics_enabled = bool(getattr(ctx.settings, "metrics_enabled", True))
    attributes = _run_span_attributes(agent, config, ctx, span_run_id, parent_run_id, resumed=True)
    with span(
        "agent.run",
        attributes=attributes,
        ignore_exceptions=(AgentInterrupted, asyncio.CancelledError),
    ) as run_span:
        try:
            result = await _resume_impl(
                agent,
                gateway,
                config,
                ctx,
                resume_value,
                event_sink=event_sink,
                cancel_check=cancel_check,
                run_id=run_id,
                parent_run_id=parent_run_id,
                checkpointer=checkpointer,
                thread_id=thread_id,
                reasoning_sink=reasoning_sink,
                usage_sink=usage_sink,
            )
        except AgentInterrupted:
            run_span.set_attribute("approval_required", True)
            raise
        except asyncio.CancelledError:
            run_span.set_attribute("stop_reason", "cancelled")
            record_run(
                agent.name,
                "cancelled",
                time.monotonic() - started,
                enabled=metrics_enabled,
            )
            raise
        except BaseException:
            run_span.set_attribute("stop_reason", "error")
            record_run(
                agent.name,
                "error",
                time.monotonic() - started,
                enabled=metrics_enabled,
            )
            raise
        else:
            _annotate_run_span(run_span, result)
            record_run(
                agent.name,
                result.stop_reason,
                time.monotonic() - started,
                enabled=metrics_enabled,
            )
            return result


async def _resume_impl(
    agent: AgentSpec,
    gateway: LLMGateway,
    config: LLMConfig,
    ctx: ToolContext,
    resume_value: Any,
    *,
    event_sink: Callable[[Event], Awaitable[None] | None] | None = None,
    cancel_check: Callable[[], bool | Awaitable[bool]] | None = None,
    run_id: str | None = None,
    parent_run_id: str | None = None,
    checkpointer: Any | None = None,
    thread_id: str | None = None,
    reasoning_sink: ReasoningSink | None = None,
    usage_sink: UsageSink | None = None,
) -> AgentResult:
    """用 ``Command(resume=resume_value)`` 恢复暂停在同一 thread 上的图。

    ``thread_id``（或 ``ctx.extra["langgraph_thread_id"]``）必须与首次运行
    一致；``run_id`` 建议沿用首次运行，保证事件归属与运行记录一致。
    """
    saver = _resolve_checkpointer(ctx, checkpointer)
    if saver is None:
        raise RuntimeError("恢复 agent 运行需要 LangGraph checkpointer")
    effective_thread = cast(
        str, thread_id or (ctx.extra or {}).get("langgraph_thread_id") or run_id
    )
    if not effective_thread:
        raise RuntimeError("恢复 agent 运行需要 thread_id 或 run_id")
    run_id = run_id or effective_thread
    runtime = _make_runtime(
        agent,
        gateway,
        config,
        ctx,
        event_sink=event_sink,
        cancel_check=cancel_check,
        run_id=run_id,
        parent_run_id=parent_run_id,
        reasoning_sink=reasoning_sink,
        usage_sink=usage_sink,
    )
    try:
        await _prepare_runtime(runtime)
        graph = _compile_graph(runtime, saver)
        state = cast(
            AgentGraphState,
            await graph.ainvoke(
                Command(resume=resume_value),
                _run_config(runtime, effective_thread),
            ),
        )
        interrupts = _extract_interrupts(state)
        if interrupts:
            raise AgentInterrupted(
                run_id=run_id,
                session_id=ctx.session_id,
                interrupts=interrupts,
                state=cast(dict[str, Any], state),
                events=runtime.events,
                thread_id=effective_thread,
            )
        return _to_agent_result(state, runtime)
    except AgentInterrupted:
        raise
    except Exception as exc:
        await _emit_error(runtime, exc)
        raise


__all__ = [
    "AgentGraphState",
    "AgentInterrupted",
    "LOOP_CAP_TEXT",
    "QUOTA_CAP_TEXT",
    "ReasoningSink",
    "build_messages",
    "resume",
    "run",
]
