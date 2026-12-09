"""简历助手 preset：简历工具 + 建议动作。"""

from __future__ import annotations

from typing import Any

from ...mcp_tools import call_mcp_tool, resume_tool_definitions, tool_result_text
from ..models import AgentSpec, Observation, ToolBinding, ToolSpec
from ..tools import StaticToolSource, ToolContext

SYSTEM_PROMPT = (
    "你是专业的中文简历助手，帮用户撰写和润色 Markdown 格式的简历。"
    "给用户展示简历正文时，完整文本必须放在 ```markdown 代码块里输出。"
    "信息不足时主动提出有针对性的问题，不要编造经历；"
    "用户提供现成材料时可以一次性给出初稿。"
    "修改完成后建议用户保存简历，用户明确要求保存时才调用工具"
    "（需要简历标题和正文）。绝不编造个人信息；"
    "用户询问已保存的简历时可以调用工具列出清单。"
    "用户上传的作品图可以用 Markdown 图片语法引用：![说明](asset://<id>)；"
    "不要编造 asset id；简历照片由工作台单独设置。"
)

MAX_LOOPS = 8


def _to_specs() -> list[ToolSpec]:
    """把 OpenAI function 定义转成框架的 ToolSpec。"""
    specs: list[ToolSpec] = []
    for definition in resume_tool_definitions():
        function = definition["function"]
        specs.append(
            ToolSpec(
                name=function["name"],
                description=function["description"],
                parameters=function["parameters"],
                source="resume",
                destructive=False,
            )
        )
    return specs


async def _execute(spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext) -> Observation:
    ok, payload = await call_mcp_tool(spec.name, arguments, ctx.token, ctx.tool_bridge_url)
    if ok:
        # meta.data 让工具结果事件带上简历 id，checkpoint 回退可据此撤销新建简历
        return Observation(
            ok=True, text=tool_result_text(payload), data=payload, meta={"data": payload}
        )
    return Observation(ok=False, text=str(payload))


RESUME_SPECS = _to_specs()


def make_agent(executor=None) -> AgentSpec:
    """构造简历 agent；测试可传入自定义异步 executor。"""
    source = StaticToolSource("resume", RESUME_SPECS, executor or _execute)
    return AgentSpec(
        name="resume",
        title="简历助手",
        description="可以保存、列出简历的 Markdown 简历助手。",
        system_prompt=SYSTEM_PROMPT,
        tools=ToolBinding(sources=(source,)),
        max_loops=MAX_LOOPS,
        history_limit=40,
        temperature=0.3,
        workspace_tools=True,
        suggestion_mode="resume",
        skills_enabled=True,
        knowledge_enabled=True,
        web_search_enabled=True,
    )


RESUME_TOOLS = StaticToolSource("resume", RESUME_SPECS, _execute)
RESUME_AGENT = make_agent(_execute)
