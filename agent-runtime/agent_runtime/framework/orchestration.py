"""多 agent 编排：planner/executor、delegate 与 handoff。

设计取舍（见 design D8）：
- delegate 在**同一会话、同一 workspace** 启动子运行，子事件带 parent_run_id；
- handoff 通过工具设置 ctx.extra["handoff_to"]，当前 agent 结束后由编排层接管；
- 深度、总模型调用次数与 handoff 次数都有上限，超限返回错误观察或终止。
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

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

    return Usage(
        prompt_tokens=add(a.prompt_tokens, b.prompt_tokens),
        completion_tokens=add(a.completion_tokens, b.completion_tokens),
        total_tokens=add(a.total_tokens, b.total_tokens),
        cost=add(a.cost, b.cost),
        latency_ms=add(a.latency_ms, b.latency_ms),
        llm_calls=a.llm_calls + b.llm_calls,
    )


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
) -> AgentResult:
    """异步运行一个带 delegate/handoff 能力的 agent。"""
    run_id = run_id or str(uuid.uuid4())
    budget = {"depth": 0, "llm_calls": 0, "handoffs": 0}
    ctx.extra = dict(ctx.extra or {})
    ctx.extra["orchestration"] = budget
    extra_events: list[Any] = []
    extra_tools: list[str] = []

    def child_ctx(target: AgentSpec, depth: int) -> ToolContext:
        return ToolContext(
            token=ctx.token,
            tool_bridge_url=ctx.tool_bridge_url,
            user_id=ctx.user_id,
            session_id=ctx.session_id,
            agent_name=target.name,
            hub_server_url=ctx.hub_server_url,
            workspace=ctx.workspace,
            cancel_check=ctx.cancel_check,
            db_session=ctx.db_session,
            settings=ctx.settings,
            app_config=ctx.app_config,
            extra={"orchestration": budget, "depth": depth},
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
        child_messages = [
            {"role": "system", "content": target.system_prompt},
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
            )
        except Exception as exc:  # noqa: BLE001 - 子失败作为观察返回父 agent
            return Observation(ok=False, text=f"子 agent 失败: {exc.__class__.__name__}: {exc}")
        budget["llm_calls"] += result.metrics.llm_calls
        extra_events.extend(result.events)
        extra_tools.extend(result.executed_tools)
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
    )
    budget["llm_calls"] += parent.metrics.llm_calls

    def combined(result: AgentResult, handoff_event=None) -> AgentResult:
        events = list(result.events) + extra_events
        if handoff_event is not None:
            events.append(handoff_event)
        return AgentResult(
            reply=result.reply,
            executed_tools=list(result.executed_tools) + extra_tools,
            events=events,
            stop_reason=result.stop_reason,
            metrics=result.metrics,
        )

    target_name = ctx.extra.pop("handoff_to", None)
    if not target_name:
        result = combined(parent)
        if budget["llm_calls"] > max_total_calls:
            result.stop_reason = "loop_cap"
        return result

    target = registry.get(target_name)
    if target is None or not target.enabled:
        return combined(parent)

    handoff_event = HandoffEvent(
        session_id=ctx.session_id,
        run_id=run_id,
        agent=agent.name,
        from_agent=agent.name,
        to_agent=target.name,
    )
    if event_sink is not None:
        sink_result = event_sink(handoff_event)
        if inspect.isawaitable(sink_result):
            await sink_result

    child_messages = list(messages)
    if parent.reply:
        child_messages.append({"role": "assistant", "content": parent.reply})
    try:
        child = await run_agent(
            target,
            child_messages,
            gateway,
            config,
            child_ctx(target, budget["depth"] + 1),
            event_sink=event_sink,
            run_id=run_id,
            parent_run_id=run_id,
            cancel_check=ctx.cancel_check,
        )
    except Exception as exc:  # noqa: BLE001 - 交接失败也要给出可读结果
        return AgentResult(
            reply=f"交接给 {target.name} 后执行失败: {exc.__class__.__name__}",
            executed_tools=list(parent.executed_tools) + extra_tools,
            events=combined(parent).events + [handoff_event],
            stop_reason="error",
            metrics=parent.metrics,
        )

    budget["llm_calls"] += child.metrics.llm_calls
    events = combined(parent).events + [handoff_event] + list(child.events)
    result = AgentResult(
        reply=child.reply,
        executed_tools=list(parent.executed_tools) + extra_tools + list(child.executed_tools),
        events=events,
        stop_reason=child.stop_reason,
        metrics=_add_usage(parent.metrics, child.metrics),
        handoff_to=target.name,
    )
    if budget["llm_calls"] > max_total_calls:
        result.stop_reason = "loop_cap"
    return result
