"""多 agent 编排：planner/executor、delegate 与 handoff。

实现方式（design D1/D10）：

- parent/handoff 由一个小型 LangGraph 编排图驱动，parent 与目标 agent 都通过
  :func:`agent_runtime.framework.agent.run` 作为子图执行；
- delegate 作为父图 ``execute_tools`` 节点内的一个工具，调用子 agent 子图；
- 子事件带 ``parent_run_id``，深度、总模型调用次数与 handoff 次数共享同一
  budget，超限返回错误观察或终止（与迁移前一致）。
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from ..prompt_security import apply_prompt_security
from .agent import AgentInterrupted, ReasoningSink, TokenSink, UsageSink
from .agent import resume as resume_agent
from .agent import run as run_agent
from .llm import LLMConfig, LLMGateway
from .models import (
    AgentResult,
    AgentSpec,
    HandoffEvent,
    Observation,
    ToolBinding,
    ToolSpec,
    Usage,
)
from .tools import ToolContext
from .workspace import build_workspace_source

DELEGATE_TOOL = ToolSpec(
    name="delegate",
    description=(
        "把任务交给另一个 agent 执行。目标 agent 在同一会话与工作区运行，"
        "返回其最终文本。适合 planner 把执行交给 executor。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "agent": {"type": "string", "description": "目标 agent 名称，如 executor"},
            "task": {"type": "string", "description": "完整、可执行的任务说明"},
        },
        "required": ["agent", "task"],
    },
    read_only=False,
)

HANDOFF_TOOL = ToolSpec(
    name="handoff",
    description="把控制权交给另一个 agent，当前 agent 结束。",
    parameters={
        "type": "object",
        "properties": {
            "agent": {"type": "string", "description": "目标 agent 名称"},
            "reason": {"type": "string", "description": "交接原因"},
        },
        "required": ["agent"],
    },
    read_only=False,
)


class DelegationSource:
    """把 delegate/handoff 暴露成模型可调用的工具。"""

    name = "delegation"

    def __init__(
        self,
        delegate: Callable[[str, str, ToolContext], Awaitable[Observation]],
        handoff: Callable[[str, str, ToolContext], Awaitable[Observation]],
    ):
        self._delegate = delegate
        self._handoff = handoff

    async def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        return [DELEGATE_TOOL, HANDOFF_TOOL]

    async def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        agent = arguments.get("agent")
        if not isinstance(agent, str) or not agent.strip():
            return Observation(ok=False, text=f"{spec.name} 需要非空 agent 参数")
        if spec.name == "delegate":
            task = arguments.get("task")
            if not isinstance(task, str) or not task.strip():
                return Observation(ok=False, text="delegate 需要非空 task 参数")
            return await self._delegate(agent.strip(), task, ctx)
        if spec.name == "handoff":
            reason = arguments.get("reason")
            return await self._handoff(
                agent.strip(), reason if isinstance(reason, str) else "", ctx
            )
        return Observation(ok=False, text=f"未知编排工具: {spec.name}")


def _add_usage(a: Usage, b: Usage) -> Usage:
    def add(x, y):
        if x is None and y is None:
            return None
        return (x or 0) + (y or 0)

    model_usage: dict[str, dict[str, int]] = {}
    for source in (a.model_usage or {}, b.model_usage or {}):
        for model, detail in source.items():
            if not isinstance(detail, dict):
                continue
            entry = model_usage.setdefault(
                str(model),
                {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "calls": 0},
            )
            for key in ("prompt_tokens", "completion_tokens", "cached_tokens", "calls"):
                entry[key] = int(entry.get(key) or 0) + int(detail.get(key) or 0)
            # 重试/fallback 只在存在时保留，兼容旧数据与既有序列化形状。
            for key in ("retries", "fallbacks"):
                if key in detail:
                    entry[key] = int(entry.get(key) or 0) + int(detail.get(key) or 0)
    return Usage(
        prompt_tokens=add(a.prompt_tokens, b.prompt_tokens),
        completion_tokens=add(a.completion_tokens, b.completion_tokens),
        total_tokens=add(a.total_tokens, b.total_tokens),
        latency_ms=add(a.latency_ms, b.latency_ms),
        llm_calls=a.llm_calls + b.llm_calls,
        cache_hit_tokens=add(a.cache_hit_tokens, b.cache_hit_tokens),
        cache_miss_tokens=add(a.cache_miss_tokens, b.cache_miss_tokens),
        cache_write_tokens=add(a.cache_write_tokens, b.cache_write_tokens),
        model_usage=model_usage,
        llm_retries=a.llm_retries + b.llm_retries,
        llm_fallbacks=a.llm_fallbacks + b.llm_fallbacks,
    )


def _merge_diagnostics(
    primary: dict[str, Any] | None,
    *others: dict[str, Any] | None,
) -> dict[str, Any]:
    """合并 parent/child 运行的缓存诊断；primary 的稳定前缀优先。"""
    merged = dict(primary or {})
    reasons: list[str] = []
    for item in (primary, *others):
        if not isinstance(item, dict):
            continue
        for reason in item.get("cache_reset_reasons") or []:
            if isinstance(reason, str) and reason not in reasons:
                reasons.append(reason)
        for key in (
            "prefix_signature",
            "memory_signature",
            "model",
            "provider",
            "output_safety",
            "citations",
        ):
            if merged.get(key) is None and item.get(key) is not None:
                merged[key] = item[key]
    if reasons:
        merged["cache_reset_reasons"] = reasons
    return merged


def _merge_reasoning(*values: str | None) -> str:
    """按出现顺序合并父/子 agent 的思考内容。

    跳过空值，并用 ``\\n\\n`` 连接；完全相同的非空内容只保留一次，避免
    delegate/handoff 的多条路径把同一段思考重复写入结果。
    """
    merged: list[str] = []
    for value in values:
        if not value:
            continue
        text = value.strip()
        if not text or text in merged:
            continue
        merged.append(text)
    return "\n\n".join(merged)


async def _emit_sink(sink: Callable[[Any], Awaitable[None] | None] | None, event: Any) -> None:
    if sink is None:
        return
    result = sink(event)
    if inspect.isawaitable(result):
        await result


class _OrchestrationState(TypedDict, total=False):
    result: AgentResult | None
    handoff_to: str | None


async def run_orchestrated(
    agent: AgentSpec,
    messages: list[dict[str, Any]],
    gateway: LLMGateway,
    config: LLMConfig,
    ctx: ToolContext,
    registry: Mapping[str, AgentSpec],
    *,
    event_sink: Callable[[Any], Awaitable[None] | None] | None = None,
    run_id: str | None = None,
    max_depth: int = 2,
    max_total_calls: int = 32,
    max_handoffs: int = 3,
    checkpointer: Any | None = None,
    thread_id: str | None = None,
    input_state: dict[str, Any] | None = None,
    token_sink: TokenSink | None = None,
    reasoning_sink: ReasoningSink | None = None,
    usage_sink: UsageSink | None = None,
) -> AgentResult:
    """异步运行一个带 delegate/handoff 能力的 agent。"""
    run_id = run_id or str(uuid.uuid4())
    budget = {"depth": 0, "llm_calls": 0, "handoffs": 0}
    ctx.extra = dict(ctx.extra or {})
    ctx.extra["orchestration"] = budget
    extra_events: list[Any] = []
    extra_tools: list[str] = []
    extra_reasoning: list[str] = []
    base_thread = thread_id or ctx.extra.get("langgraph_thread_id") or run_id
    child_seq = {"n": 0}

    def next_thread(target: AgentSpec, depth: int) -> str:
        child_seq["n"] += 1
        # 子 agent thread 是按运行隔离的：同一会话多轮 planning 不会把子图
        # 的历史反复追加到同一 thread。
        return f"{base_thread}:{target.name}:{depth}:{run_id}:{child_seq['n']}"

    def child_ctx(target: AgentSpec, depth: int) -> ToolContext:
        child_extra: dict[str, Any] = {"orchestration": budget, "depth": depth}
        guard = (ctx.extra or {}).get("quota_guard")
        if guard is not None:
            child_extra["quota_guard"] = guard
        return ToolContext(
            token=ctx.token,
            tool_bridge_url=ctx.tool_bridge_url,
            user_id=ctx.user_id,
            session_id=ctx.session_id,
            agent_name=target.name,
            workspace_id=ctx.workspace_id,
            hub_server_url=ctx.hub_server_url,
            workspace=ctx.workspace,
            cancel_check=ctx.cancel_check,
            db_session=ctx.db_session,
            settings=ctx.settings,
            app_config=ctx.app_config,
            extra=child_extra,
        )

    async def delegate(target_name: str, task: str, parent_ctx: ToolContext) -> Observation:
        target = registry.get(target_name)
        if target is None or not target.enabled:
            return Observation(ok=False, text=f"未知 agent: {target_name}")
        depth = int(parent_ctx.extra.get("depth", 0)) + 1
        if depth > max_depth:
            return Observation(ok=False, text=f"delegate 深度超过上限（{max_depth}）")
        if budget["llm_calls"] >= max_total_calls:
            return Observation(ok=False, text="模型调用预算已用尽，无法继续 delegate")
        secured_target = apply_prompt_security(target, parent_ctx.settings)
        child_messages = [
            {"role": "system", "content": secured_target.system_prompt},
            {"role": "user", "content": task},
        ]
        # 子 agent 也挂上同一个 delegation source：嵌套 delegate 才能被深度
        # 限制观察到，而不是变成“未知工具”。
        child_sources = list(target.tools.sources)
        child_allow = target.tools.allow
        if parent_ctx.workspace is not None and target.workspace_tools:
            # 子 agent 与父 agent 共享同一会话工作区；按角色限制可见工具。
            # 与父 agent 一样必须走 sandbox，不能回退到进程内工具源。
            workspace_source = build_workspace_source(parent_ctx.workspace.settings, True)
            if workspace_source is not None:
                child_sources.append(workspace_source)
                workspace_names = (
                    {"glob", "grep"}
                    if target.name in ("planner", "planning")
                    else {"terminal", "file_editor", "glob", "grep"}
                )
                child_allow = None if child_allow is None else child_allow | workspace_names
        child_allow = None if child_allow is None else child_allow | {"delegate", "handoff"}
        child_binding = ToolBinding(
            sources=tuple(child_sources) + (source,),
            allow=child_allow,
            deny=target.tools.deny,
        )
        child_agent = target.model_copy(update={"tools": child_binding})
        try:
            result = await run_agent(
                child_agent,
                child_messages,
                gateway,
                config,
                child_ctx(target, depth),
                event_sink=event_sink,
                run_id=run_id,
                parent_run_id=run_id,
                cancel_check=ctx.cancel_check,
                checkpointer=checkpointer,
                thread_id=next_thread(target, depth),
                token_sink=token_sink,
                reasoning_sink=reasoning_sink,
                usage_sink=usage_sink,
            )
        except AgentInterrupted:
            raise
        except Exception as exc:  # noqa: BLE001 - 子失败作为观察返回父 agent
            return Observation(ok=False, text=f"子 agent 失败: {exc.__class__.__name__}: {exc}")
        budget["llm_calls"] += result.metrics.llm_calls
        extra_events.extend(result.events)
        extra_tools.extend(result.executed_tools)
        if result.reasoning:
            extra_reasoning.append(result.reasoning)
        if result.stop_reason == "error":
            return Observation(ok=False, text=result.reply or "子 agent 执行失败")
        return Observation(
            ok=True,
            text=result.reply or "（子 agent 未返回文本）",
            data={"agent": target.name, "stop_reason": result.stop_reason},
        )

    async def handoff(target_name: str, reason: str, parent_ctx: ToolContext) -> Observation:
        target = registry.get(target_name)
        if target is None or not target.enabled:
            return Observation(ok=False, text=f"未知 agent: {target_name}")
        budget["handoffs"] += 1
        if budget["handoffs"] > max_handoffs:
            return Observation(ok=False, text=f"handoff 次数超过上限（{max_handoffs}）")
        ctx.extra["handoff_to"] = target.name
        return Observation(
            ok=True, text=f"已交接给 {target.name}" + (f"：{reason}" if reason else "")
        )

    source = DelegationSource(delegate, handoff)
    allow = None if agent.tools.allow is None else (agent.tools.allow | {"delegate", "handoff"})
    binding = ToolBinding(
        sources=tuple(agent.tools.sources) + (source,),
        allow=allow,
        deny=agent.tools.deny,
    )
    augmented = agent.model_copy(update={"tools": binding})

    def combined(result: AgentResult) -> AgentResult:
        return AgentResult(
            reply=result.reply,
            reasoning=_merge_reasoning(result.reasoning, *extra_reasoning),
            executed_tools=list(result.executed_tools) + extra_tools,
            events=list(result.events) + extra_events,
            stop_reason=result.stop_reason,
            metrics=result.metrics,
            diagnostics=_merge_diagnostics(result.diagnostics),
            structured_output=result.structured_output,
        )

    async def run_parent(state: _OrchestrationState) -> _OrchestrationState:
        parent = await run_agent(
            augmented,
            messages,
            gateway,
            config,
            ctx,
            event_sink=event_sink,
            run_id=run_id,
            parent_run_id=None,
            cancel_check=ctx.cancel_check,
            checkpointer=checkpointer,
            thread_id=base_thread,
            input_state=input_state,
            token_sink=token_sink,
            reasoning_sink=reasoning_sink,
            usage_sink=usage_sink,
        )
        budget["llm_calls"] += parent.metrics.llm_calls
        combined_parent = combined(parent)
        target_name = ctx.extra.pop("handoff_to", None)
        target = registry.get(target_name) if target_name else None
        if target is None or not target.enabled:
            target_name = None
        return {"result": combined_parent, "handoff_to": target_name}

    def route_after_parent(state: _OrchestrationState) -> str:
        return "handoff" if state.get("handoff_to") else "done"

    async def run_handoff(state: _OrchestrationState) -> _OrchestrationState:
        parent_result = state.get("result")
        target_name = state.get("handoff_to")
        assert parent_result is not None and target_name
        target = registry[target_name]
        handoff_event = HandoffEvent(
            session_id=ctx.session_id,
            run_id=run_id,
            agent=agent.name,
            from_agent=agent.name,
            to_agent=target.name,
        )
        await _emit_sink(event_sink, handoff_event)
        child_messages = list(messages)
        if parent_result.reply:
            child_messages.append({"role": "assistant", "content": parent_result.reply})
        target_spec = target
        if agent.response_schema is not None and target.response_schema is None:
            # 父 agent 通过请求/声明要求结构化输出时，交接后的最终输出沿用同一 schema。
            target_spec = target.model_copy(
                update={
                    "response_schema": agent.response_schema,
                    "structured_retries": agent.structured_retries,
                }
            )
        try:
            child = await run_agent(
                target_spec,
                child_messages,
                gateway,
                config,
                child_ctx(target, budget["depth"] + 1),
                event_sink=event_sink,
                run_id=run_id,
                parent_run_id=run_id,
                cancel_check=ctx.cancel_check,
                checkpointer=checkpointer,
                thread_id=next_thread(target, budget["depth"] + 1),
                token_sink=token_sink,
                reasoning_sink=reasoning_sink,
                usage_sink=usage_sink,
            )
        except AgentInterrupted:
            raise
        except Exception as exc:  # noqa: BLE001 - 交接失败也要给出可读结果
            return {
                "result": AgentResult(
                    reply=f"交接给 {target.name} 后执行失败: {exc.__class__.__name__}",
                    reasoning=_merge_reasoning(parent_result.reasoning),
                    executed_tools=list(parent_result.executed_tools),
                    events=list(parent_result.events) + [handoff_event],
                    stop_reason="error",
                    metrics=parent_result.metrics,
                    diagnostics=_merge_diagnostics(parent_result.diagnostics),
                    structured_output=None,
                ),
                "handoff_to": None,
            }
        budget["llm_calls"] += child.metrics.llm_calls
        return {
            "result": AgentResult(
                reply=child.reply,
                reasoning=_merge_reasoning(parent_result.reasoning, child.reasoning),
                executed_tools=list(parent_result.executed_tools) + list(child.executed_tools),
                events=list(parent_result.events) + [handoff_event] + list(child.events),
                stop_reason=child.stop_reason,
                metrics=_add_usage(parent_result.metrics, child.metrics),
                diagnostics=_merge_diagnostics(child.diagnostics, parent_result.diagnostics),
                handoff_to=target.name,
                structured_output=child.structured_output,
            ),
            "handoff_to": None,
        }

    builder = StateGraph(_OrchestrationState)
    builder.add_node("parent", run_parent)
    builder.add_node("handoff", run_handoff)
    builder.add_edge(START, "parent")
    builder.add_conditional_edges("parent", route_after_parent, {"handoff": "handoff", "done": END})
    builder.add_edge("handoff", END)
    graph = builder.compile()
    final = await graph.ainvoke({"result": None, "handoff_to": None})
    result = final.get("result")
    if result is None:  # pragma: no cover - parent 节点必定写入结果
        raise RuntimeError("orchestration 图未产生结果")
    if budget["llm_calls"] > max_total_calls:
        result.stop_reason = "loop_cap"
    return result


def _base_thread_from(thread_id: str | None) -> str:
    """从子 agent thread 还原顶层 base thread。"""
    if not thread_id:
        return ""
    parts = thread_id.split(":")
    if len(parts) >= 5 and parts[-3].isdigit():
        return ":".join(parts[:-4])
    return thread_id


def _resume_target(
    agent: AgentSpec,
    registry: Mapping[str, AgentSpec],
    thread_id: str | None,
    base_thread: str,
) -> tuple[AgentSpec, int]:
    """根据中断 thread 找到需要恢复的 agent。

    子 agent 的 thread 形如 ``<base>:<name>:<depth>:<run>:<seq>``；主 thread
    只有一个 uuid，表示中断发生在顶层 agent 图上。
    """
    if not thread_id:
        return agent, 0
    parts = thread_id.split(":")
    if len(parts) < 4:
        return agent, 0
    name: str | None = None
    depth = 1
    if len(parts) >= 5:
        name = parts[-4]
        try:
            depth = max(1, int(parts[-3]))
        except ValueError:
            depth = 1
    elif len(parts) >= 4:
        name = parts[-3]
        try:
            depth = max(1, int(parts[-2]))
        except ValueError:
            depth = 1
    target = registry.get(name) if name else None
    if target is not None and target.enabled:
        return target, depth
    return agent, 0


def _resume_spec(target: AgentSpec, ctx: ToolContext) -> AgentSpec:
    """恢复时为 agent 补齐与首次运行一致的 workspace / delegation 工具源。"""
    if not target.workspace_tools and not target.tools.sources:
        return target

    async def unavailable_delegate(name: str, task: str, parent_ctx: ToolContext) -> Observation:
        return Observation(ok=False, text="编排恢复模式下不能再次 delegate，请重新发起任务")

    async def unavailable_handoff(name: str, reason: str, parent_ctx: ToolContext) -> Observation:
        return Observation(ok=False, text="编排恢复模式下不能再次 handoff，请重新发起任务")

    sources = list(target.tools.sources)
    allow = target.tools.allow
    if ctx.workspace is not None and target.workspace_tools:
        workspace_source = build_workspace_source(ctx.workspace.settings, True)
        if workspace_source is not None:
            sources.append(workspace_source)
            names = (
                {"glob", "grep"}
                if target.name in ("planner", "planning")
                else {"terminal", "file_editor", "glob", "grep"}
            )
            allow = None if allow is None else allow | names
    sources.append(DelegationSource(unavailable_delegate, unavailable_handoff))
    allow = None if allow is None else allow | {"delegate", "handoff"}
    binding = ToolBinding(
        sources=tuple(sources),
        allow=allow,
        deny=target.tools.deny,
    )
    return target.model_copy(update={"tools": binding})


def _resume_ctx(ctx: ToolContext, target: AgentSpec, depth: int) -> ToolContext:
    extra = dict(ctx.extra or {})
    # 保留 prepare/extension 等请求级钩子，仅重置编排预算与深度。
    extra.update(
        {
            "orchestration": {"depth": depth, "llm_calls": 0, "handoffs": 0},
            "depth": depth,
        }
    )
    return ToolContext(
        token=ctx.token,
        tool_bridge_url=ctx.tool_bridge_url,
        user_id=ctx.user_id,
        session_id=ctx.session_id,
        agent_name=target.name,
        workspace_id=ctx.workspace_id,
        hub_server_url=ctx.hub_server_url,
        workspace=ctx.workspace,
        cancel_check=ctx.cancel_check,
        db_session=ctx.db_session,
        settings=ctx.settings,
        app_config=ctx.app_config,
        extra=extra,
    )


async def _finalize_orchestration(
    agent: AgentSpec,
    gateway: LLMGateway,
    config: LLMConfig,
    ctx: ToolContext,
    registry: Mapping[str, AgentSpec],
    *,
    checkpointer: Any | None,
    base_thread: str,
    run_id: str,
    event_sink: Callable[[Any], Awaitable[None] | None] | None,
    child_reply: str,
    reasoning_sink: ReasoningSink | None = None,
    usage_sink: UsageSink | None = None,
) -> AgentResult | None:
    """子 agent 审批恢复后，从父 checkpoint 继续完整编排工作流。

    把子结果作为 delegate 的 ToolMessage 注入父状态，再用新的编排 thread
    重新执行；父 agent 仍可使用 delegate/handoff，编排调度与预算逻辑复用
    :func:`run_orchestrated`。
    """
    if checkpointer is None:
        return None

    from langchain_core.messages import AIMessage, ToolMessage

    try:
        source = await checkpointer.aget_tuple({"configurable": {"thread_id": base_thread}})
    except Exception:  # noqa: BLE001 - 读取失败时保持旧行为
        return None
    if source is None:
        return None

    values = dict(source.checkpoint.get("channel_values") or {})
    messages = list(values.get("messages") or [])
    tool_call_id: str | None = None
    tool_name = "delegate"
    for message in reversed(messages):
        if isinstance(message, AIMessage) and getattr(message, "tool_calls", None):
            call = message.tool_calls[-1]
            tool_call_id = call.get("id")
            tool_name = call.get("name") or "delegate"
            break
    if not tool_call_id:
        return None

    messages.append(
        ToolMessage(
            content=child_reply or "（子 agent 未返回文本）",
            tool_call_id=tool_call_id,
            name=tool_name,
        )
    )
    state = dict(values)
    state.update(
        {
            "messages": messages,
            "pending_tool_calls": [],
            "approval": None,
            "finished": False,
            "stop_reason": None,
            "reply": None,
            "phase": "loop",
        }
    )
    try:
        return await run_orchestrated(
            agent,
            [],
            gateway,
            config,
            ctx,
            registry,
            event_sink=event_sink,
            run_id=run_id,
            checkpointer=checkpointer,
            thread_id=f"{base_thread}:final:{run_id}",
            input_state=state,
            reasoning_sink=reasoning_sink,
            usage_sink=usage_sink,
        )
    except AgentInterrupted:
        raise
    except Exception:  # noqa: BLE001 - 收尾失败时返回子结果
        return None


async def resume_orchestrated(
    agent: AgentSpec,
    gateway: LLMGateway,
    config: LLMConfig,
    ctx: ToolContext,
    registry: Mapping[str, AgentSpec],
    resume_value: Any,
    *,
    event_sink: Callable[[Any], Awaitable[None] | None] | None = None,
    run_id: str | None = None,
    thread_id: str | None = None,
    checkpointer: Any | None = None,
    reasoning_sink: ReasoningSink | None = None,
    usage_sink: UsageSink | None = None,
) -> AgentResult:
    """恢复编排运行中暂停的图。

    编排图本身是无状态的调度器，真正被 LangGraph interrupt 暂停的是顶层或
    delegate/handoff 子 agent 图。这里从 ``thread_id`` 识别目标 agent，并用
    ``Command(resume=...)`` 恢复同一 thread；子 agent 完成后，用父 agent 的
    checkpoint 状态 + 子结果补跑一次收尾汇报。
    """
    run_id = run_id or str(uuid.uuid4())
    base_thread = _base_thread_from(thread_id) or ctx.extra.get("langgraph_thread_id") or run_id
    target, depth = _resume_target(agent, registry, thread_id, base_thread)
    spec = _resume_spec(target, ctx)
    child_ctx = _resume_ctx(ctx, target, depth)
    result = await resume_agent(
        spec,
        gateway,
        config,
        child_ctx,
        resume_value,
        event_sink=event_sink,
        cancel_check=ctx.cancel_check,
        run_id=run_id,
        parent_run_id=run_id if depth else None,
        checkpointer=checkpointer,
        thread_id=thread_id or base_thread,
        reasoning_sink=reasoning_sink,
        usage_sink=usage_sink,
    )
    if depth == 0:
        return result

    final = await _finalize_orchestration(
        agent,
        gateway,
        config,
        ctx,
        registry,
        checkpointer=checkpointer,
        base_thread=base_thread,
        run_id=run_id,
        event_sink=event_sink,
        child_reply=result.reply,
        reasoning_sink=reasoning_sink,
        usage_sink=usage_sink,
    )
    if final is None:
        return result
    return AgentResult(
        reply=final.reply,
        reasoning=_merge_reasoning(result.reasoning, final.reasoning),
        executed_tools=list(result.executed_tools) + list(final.executed_tools),
        events=list(result.events) + list(final.events),
        stop_reason=final.stop_reason,
        metrics=_add_usage(result.metrics, final.metrics),
        diagnostics=_merge_diagnostics(final.diagnostics, result.diagnostics),
        structured_output=final.structured_output,
    )
