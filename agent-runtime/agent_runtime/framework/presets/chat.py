"""日常聊天 preset：无工具，保留多轮上下文。"""

from ..models import AgentSpec, ToolBinding

SYSTEM_PROMPT = "你是一个友好的中文日常聊天助手，回答简洁自然、口语化。"

CHAT_AGENT = AgentSpec(
    name="chat",
    title="日常聊天",
    description="无工具的日常聊天助手，保留最近多轮上下文。",
    system_prompt=SYSTEM_PROMPT,
    tools=ToolBinding(),
    max_loops=8,
    history_limit=40,
    temperature=0.3,
    workspace_tools=True,
    skills_enabled=True,
    knowledge_enabled=True,
)
