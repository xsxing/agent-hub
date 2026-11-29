"""把会话绑定的知识库说明组装进 system prompt。"""

from __future__ import annotations

from ..framework.config import Settings
from ..framework.models import AgentSpec, ToolBinding
from .models import KnowledgeBase
from .tool import KnowledgeToolSource


def compose_knowledge_prompt(base_prompt: str, kbs: list[KnowledgeBase]) -> str:
    if not kbs:
        return base_prompt
    lines = [
        base_prompt.rstrip(),
        "",
        "## 可检索知识库",
        "本会话绑定了以下知识库；回答政策、产品文档、资料类事实问题时，",
        "先调用 search_knowledge 检索，并用返回片段的编号引用来源，不要编造。",
        "",
    ]
    for kb in kbs:
        description = (kb.description or "").strip()
        lines.append(f"- {kb.name}：{description}" if description else f"- {kb.name}")
    return "\n".join(lines).strip() + "\n"


def apply_knowledge(
    agent: AgentSpec, kbs: list[KnowledgeBase], settings: Settings
) -> AgentSpec:
    """返回带知识库提示词与 search_knowledge 工具的新 AgentSpec。"""
    if not kbs or not agent.knowledge_enabled:
        return agent
    system_prompt = compose_knowledge_prompt(agent.system_prompt, kbs)
    sources = tuple(agent.tools.sources) + (KnowledgeToolSource(),)
    allow = agent.tools.allow
    if allow is not None:
        allow = allow | frozenset({"search_knowledge"})
    binding = ToolBinding(
        sources=sources,
        allow=allow,
        deny=agent.tools.deny,
    )
    return agent.model_copy(
        update={"system_prompt": system_prompt, "tools": binding}
    )
