"""简历 agent 兼容层：旧 run() 签名转调通用运行时。

工具循环、事件与循环上限都在 ``framework.agent``；本模块保留原有的
``(reply, executed_tools)`` 返回形状，以及 ``call_mcp_tool`` 这个测试
monkeypatch 缝，现有端点与测试无需改写。
"""

from typing import Any

from .framework.agent import LOOP_CAP_TEXT  # noqa: F401
from .framework.agent import run as run_agent
from .framework.llm import CallableGateway, LLMConfig
from .framework.models import AgentSpec, Observation, ToolSpec
from .framework.presets.resume import (  # noqa: F401
    MAX_LOOPS,
    RESUME_AGENT,
    SYSTEM_PROMPT,
    make_agent,
)
from .framework.tools import ToolContext
from .mcp_tools import call_mcp_tool, resume_tool_definitions, tool_result_text

TOOL_NAMES = frozenset(
    definition["function"]["name"] for definition in resume_tool_definitions()
)

# 兼容层没有真实模型配置；gateway 由调用方传入的 deepseek callable 决定实际参数。
_COMPAT_CONFIG = LLMConfig(
    provider="deepseek",
    base_url="",
    api_key="",
    model="",
    temperature=0.3,
)


def _execute_compat(
    spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
) -> Observation:
    """在调用时才解析模块级 call_mcp_tool，保留测试 monkeypatch 缝。"""
    ok, payload = call_mcp_tool(spec.name, arguments, ctx.token, ctx.tool_bridge_url)
    if ok:
        return Observation(ok=True, text=tool_result_text(payload), data=payload)
    return Observation(ok=False, text=str(payload))


# 兼容层专用 spec：executor 指向本模块的 _execute_compat
_COMPAT_AGENT = make_agent(_execute_compat)


def run_result(
    messages: list[dict],
    token: str,
    mcp_url: str,
    deepseek,
    session_override: dict | None = None,
    *,
    event_sink=None,
    run_id: str | None = None,
    cancel_check=None,
    session_id: str = "",
    user_id: int = 0,
    agent: AgentSpec | None = None,
    extra: dict | None = None,
):
    """兼容层的完整结果（含事件/指标），供应用层持久化使用。

    ``agent`` 用于传入已叠加知识库/技能资源的 AgentSpec；默认沿用兼容层 spec，
    这样未绑定资源时行为与改动前完全一致。``extra`` 原样写入 ToolContext，
    供 search_knowledge / load_skill 限定会话资源范围。
    """
    ctx = ToolContext(
        token=token,
        tool_bridge_url=mcp_url,
        user_id=user_id,
        session_id=session_id,
        agent_name=RESUME_AGENT.name,
        extra=dict(extra or {}),
    )
    return run_agent(
        agent or _COMPAT_AGENT,
        messages,
        CallableGateway(deepseek, session_override),
        _COMPAT_CONFIG,
        ctx,
        event_sink=event_sink,
        run_id=run_id,
        cancel_check=cancel_check,
    )


def run(
    messages: list[dict],
    token: str,
    mcp_url: str,
    deepseek,
    session_override: dict | None = None,
) -> tuple[str, list[str]]:
    """最多 MAX_LOOPS 次工具往返，返回 (assistant 文本, 执行过的工具名)。"""
    result = run_result(messages, token, mcp_url, deepseek, session_override)
    return result.reply, result.executed_tools
