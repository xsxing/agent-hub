"""通用 agent 循环：LLM -> 工具调用 -> 观察结果 -> 继续，直到结束或达到上限。

工具中间消息只在当前请求的内存里；调用方负责把最终的 user/assistant
消息写入 messages 表。
"""

from __future__ import annotations

import inspect
import json
import uuid
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from .llm import LLMConfig, LLMGateway
from .models import (
    AgentResult,
    AgentSpec,
    AssistantMessageEvent,
    ErrorEvent,
    Event,
    FinishEvent,
    Observation,
    ToolCallEvent,
    ToolResultEvent,
    Usage,
    UserMessageEvent,
)
from .tools import ResolvedTools, ToolContext, resolve_tools

LOOP_CAP_TEXT = "工具调用次数已达上限，未能完成本次请求，请简化要求后重试。"


def build_messages(
    history_rows: Iterable[dict[str, Any]],
    new_message: str,
    system_prompt: str,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """system + 最近 limit 条 user/assistant 历史 + 本次用户消息。"""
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


def _assistant_tool_call_message(content: str, tool_calls: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": content or "",
        "tool_calls": [
            {
                "id": call.get("id", ""),
                "type": "function",
                "function": {
                    "name": call.get("name", ""),
                    "arguments": json.dumps(call.get("arguments", {}), ensure_ascii=False),
                },
            }
            for call in tool_calls
        ],
    }


def _accumulate(metrics: Usage, response) -> None:
    usage = response.usage or {}
    for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(field)
        if isinstance(value, int):
            current = getattr(metrics, field)
            setattr(metrics, field, (current or 0) + value)
    if response.cost is not None:
        metrics.cost = (metrics.cost or 0.0) + response.cost
    if response.latency_ms is not None:
        metrics.latency_ms = (metrics.latency_ms or 0.0) + response.latency_ms
    metrics.llm_calls += 1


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
) -> AgentResult:
    """异步执行一次 agent 运行。

    messages 首条应是 system，末条是本次用户消息。任何未捕获异常都会先
    写入 error 事件再向上抛，便于持久化排障；应用层负责映射 HTTP 状态。
    event_sink 可以是同步或 async callable（持久化层是 async）。
    """
    run_id = run_id or str(uuid.uuid4())
    events: list[Event] = []
    executed: list[str] = []
    metrics = Usage()
    last_text = ""

    async def emit(event: Event) -> None:
        events.append(event)
        if event_sink is not None:
            result = event_sink(event)
            if inspect.isawaitable(result):
                await result

    async def cancelled() -> bool:
        check = cancel_check or ctx.cancel_check
        if check is None:
            return False
        result = check()
        if inspect.isawaitable(result):
            result = await result
        return bool(result)

    def result(reply: str, stop_reason: str) -> AgentResult:
        return AgentResult(
            reply=reply,
            executed_tools=executed,
            events=events,
            stop_reason=stop_reason,  # type: ignore[arg-type]
            metrics=metrics,
        )

    async def finish(reply: str, stop_reason: str) -> AgentResult:
        await emit(
            FinishEvent(
                session_id=ctx.session_id,
                run_id=run_id,
                agent=agent.name,
                parent_run_id=parent_run_id,
                stop_reason=stop_reason,  # type: ignore[arg-type]
                usage=metrics,
            )
        )
        return result(reply, stop_reason)

    resolved: ResolvedTools | None = None
    try:
        if messages and messages[-1].get("role") == "user":
            await emit(
                UserMessageEvent(
                    session_id=ctx.session_id,
                    run_id=run_id,
                    agent=agent.name,
                    parent_run_id=parent_run_id,
                    content=str(messages[-1].get("content", "")),
                )
            )

        if await cancelled():
            return await finish(last_text, "cancelled")

        resolved = await resolve_tools(agent.tools, ctx)
        tool_schema = resolved.openai_definitions()

        for _ in range(agent.max_loops):
            if await cancelled():
                return await finish(last_text, "cancelled")
            response = await gateway.chat(messages, tool_schema or None, config)
            _accumulate(metrics, response)
            if response.content:
                last_text = response.content
            await emit(
                AssistantMessageEvent(
                    session_id=ctx.session_id,
                    run_id=run_id,
                    agent=agent.name,
                    parent_run_id=parent_run_id,
                    content=response.content or "",
                )
            )
            if not response.tool_calls:
                return await finish(response.content or "", "completed")

            messages.append(
                _assistant_tool_call_message(response.content or "", response.tool_calls)
            )
            for call in response.tool_calls:
                name = str(call.get("name", ""))
                arguments = call.get("arguments")
                call_id = str(call.get("id", ""))
                await emit(
                    ToolCallEvent(
                        session_id=ctx.session_id,
                        run_id=run_id,
                        agent=agent.name,
                        parent_run_id=parent_run_id,
                        tool_name=name,
                        arguments=arguments if isinstance(arguments, dict) else {},
                        tool_call_id=call_id,
                    )
                )
                if resolved.has(name) and isinstance(arguments, dict):
                    executed.append(name)
                    observation = await resolved.execute(name, arguments, ctx)
                else:
                    # 未知工具与非法参数都回“未知工具”，让模型自纠。
                    observation = Observation(ok=False, text=f"未知工具: {name}")
                await emit(
                    ToolResultEvent(
                        session_id=ctx.session_id,
                        run_id=run_id,
                        agent=agent.name,
                        parent_run_id=parent_run_id,
                        tool_name=name,
                        tool_call_id=call_id,
                        ok=observation.ok,
                        text=observation.text,
                        meta=observation.meta,
                    )
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": observation.text,
                    }
                )

        # 最后一搏：不再执行工具，模型给纯文本就用它，否则告知已达上限
        if await cancelled():
            return await finish(last_text, "cancelled")
        response = await gateway.chat(messages, tool_schema or None, config)
        _accumulate(metrics, response)
        if response.content:
            last_text = response.content
        await emit(
            AssistantMessageEvent(
                session_id=ctx.session_id,
                run_id=run_id,
                agent=agent.name,
                parent_run_id=parent_run_id,
                content=response.content or "",
            )
        )
        if response.tool_calls:
            return await finish(LOOP_CAP_TEXT, "loop_cap")
        return await finish(response.content or "", "completed")
    except Exception as exc:
        await emit(
            ErrorEvent(
                session_id=ctx.session_id,
                run_id=run_id,
                agent=agent.name,
                parent_run_id=parent_run_id,
                error_kind=str(getattr(exc, "kind", "error")),
                message=str(exc)[:500],
            )
        )
        raise
