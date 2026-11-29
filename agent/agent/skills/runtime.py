"""把技能应用到一次运行的 AgentSpec：system prompt + 只读工具源。"""

from __future__ import annotations

from ..framework.config import Settings
from ..framework.models import AgentSpec, ToolBinding
from .models import Skill
from .prompt import compose_system_prompt
from .tool import SkillToolSource


def apply_skills(
    agent: AgentSpec, skills: list[Skill], settings: Settings
) -> AgentSpec:
    """返回带技能提示词与工具的新 AgentSpec；没有绑定技能时原样返回。"""
    if not skills or not agent.skills_enabled:
        return agent

    system_prompt = compose_system_prompt(agent.system_prompt, skills, settings)
    sources = tuple(agent.tools.sources) + (SkillToolSource(),)
    allow = agent.tools.allow
    if allow is not None:
        allow = allow | frozenset({"load_skill", "read_skill_file"})
    binding = ToolBinding(
        sources=sources,
        allow=allow,
        deny=agent.tools.deny,
    )
    return agent.model_copy(
        update={"system_prompt": system_prompt, "tools": binding}
    )
