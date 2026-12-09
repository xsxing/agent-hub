"""Planning preset：planner（只读）与 executor（可写）两阶段。"""

from __future__ import annotations

from ..models import AgentSpec, ToolBinding
from ..tools import RestMcpProxySource

PLANNER_PROMPT = (
    "你是任务规划 agent。先阅读用户需求与可用信息，输出一份简洁的分步计划；"
    "不要直接修改数据。需要执行时调用 delegate 工具，把 agent 设为 executor，"
    "task 写清楚目标、约束与验收标准。计划要可执行、可分步验证。"
)

EXECUTOR_PROMPT = (
    "你是任务执行 agent。根据 delegate 传入的任务说明完成工作；"
    "可以使用工具查询或保存数据。删除类操作必须先得到用户明确确认；"
    "遇到信息不足时说明缺什么，不要编造。完成后用简洁中文汇报结果。"
)

PLANNING_PROMPT = (
    "你是 planning 工作流入口。先规划，再通过 delegate 工具把执行交给 executor。"
    "不要跳过规划直接改数据；最终向用户汇报 executor 的结果。"
)


def _read_only_source() -> RestMcpProxySource:
    return RestMcpProxySource()


PLANNER_AGENT = AgentSpec(
    name="planner",
    title="规划助手",
    description="只读地分析任务并产出计划。",
    system_prompt=PLANNER_PROMPT,
    tools=ToolBinding(
        sources=(_read_only_source(),),
        allow=frozenset({"list_resumes", "get_resume"}),
    ),
    max_loops=6,
    history_limit=40,
    temperature=0.3,
    suggestion_mode="ai",
    workspace_tools=True,
)

EXECUTOR_AGENT = AgentSpec(
    name="executor",
    title="执行助手",
    description="按计划执行工具操作。",
    system_prompt=EXECUTOR_PROMPT,
    tools=ToolBinding(
        sources=(RestMcpProxySource(),),
        deny=frozenset({"delete_resume"}),
    ),
    max_loops=8,
    history_limit=40,
    temperature=0.3,
    suggestion_mode="ai",
    workspace_tools=True,
)

PLANNING_AGENT = AgentSpec(
    name="planning",
    title="规划执行工作流",
    description="先规划再执行的 planning 工作流。",
    system_prompt=PLANNING_PROMPT,
    tools=ToolBinding(
        sources=(_read_only_source(),),
        allow=frozenset({"list_resumes", "get_resume"}),
    ),
    max_loops=8,
    history_limit=40,
    temperature=0.3,
    suggestion_mode="ai",
    workspace_tools=True,
)
