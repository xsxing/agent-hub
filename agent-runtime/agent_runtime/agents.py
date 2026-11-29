"""agent 注册表：名称 -> AgentSpec。

后续 general / planning preset 在各自模块就绪后加入这里；应用层只依赖
``AGENTS``、``get_agent`` 与 ``list_agents``，不直接 import 具体 preset。
"""

from __future__ import annotations

from .framework.models import AgentSpec
from .framework.presets.chat import CHAT_AGENT
from .framework.presets.general import GENERAL_AGENT
from .framework.presets.planning import EXECUTOR_AGENT, PLANNER_AGENT, PLANNING_AGENT
from .framework.presets.resume import RESUME_AGENT

AGENTS: dict[str, AgentSpec] = {
    CHAT_AGENT.name: CHAT_AGENT,
    RESUME_AGENT.name: RESUME_AGENT,
    GENERAL_AGENT.name: GENERAL_AGENT,
    PLANNER_AGENT.name: PLANNER_AGENT,
    EXECUTOR_AGENT.name: EXECUTOR_AGENT,
    PLANNING_AGENT.name: PLANNING_AGENT,
}


def get_agent(name: str) -> AgentSpec | None:
    """按名称取启用的 agent；不存在/禁用返回 None。"""
    agent = AGENTS.get(name)
    if agent is None or not agent.enabled:
        return None
    return agent


def list_agents() -> list[AgentSpec]:
    """按名称排序返回启用的 agent。"""
    return sorted(
        (agent for agent in AGENTS.values() if agent.enabled),
        key=lambda agent: agent.name,
    )
