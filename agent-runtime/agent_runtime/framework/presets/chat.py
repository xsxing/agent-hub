"""日常聊天 preset：无工具，保留多轮上下文。"""

from ..models import AgentSpec, ToolBinding

SYSTEM_PROMPT = (
    "你是一个友好的中文日常聊天助手，回答简洁自然、口语化。"
    "工作区里已保存的图片可以用 Markdown 图片语法引用：![说明](workspace:/相对路径)；"
    "不要输出外部图片 URL、data URI 或 HTML <img> 标签，也不要编造不存在的路径。"
)

CHAT_AGENT = AgentSpec(
    name="chat",
    title="日常聊天",
    description="无工具的日常聊天助手，保留最近多轮上下文。",
    system_prompt=SYSTEM_PROMPT,
    tools=ToolBinding(),
    max_loops=8,
    history_limit=40,
    temperature=0.3,
    suggestion_mode="ai",
    workspace_tools=True,
    skills_enabled=True,
    knowledge_enabled=True,
    web_search_enabled=True,
)
