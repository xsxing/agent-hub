"""工作区工具审计：终端命令与结果进入事件流，且不含凭据。"""

from agent_runtime.framework.agent import run
from agent_runtime.framework.config import Settings
from agent_runtime.framework.llm import LLMConfig
from agent_runtime.framework.models import AgentSpec, ApprovalPolicy, ToolBinding
from agent_runtime.framework.tools import ToolContext
from agent_runtime.framework.workspace import Workspace, WorkspaceToolSource

from tests.fakes import FakeGateway

CONFIG = LLMConfig(
    provider="deepseek", base_url="", api_key="sk-secret", model="m", temperature=0.3
)


async def test_terminal_call_and_result_are_audited(tmp_path):
    settings = Settings(
        workspace_root=str(tmp_path),
        workspace_tools_enabled=True,
    )
    workspace = Workspace(tmp_path, 1, "audit-session", settings)
    source = WorkspaceToolSource(settings)
    agent = AgentSpec(
        name="workspace-audit",
        title="审计",
        system_prompt="你是测试",
        tools=ToolBinding(sources=(source,)),
        # 本用例只验证审计事件；审批属于独立能力的测试范围。
        approval=ApprovalPolicy(mode="none"),
        workspace_tools=True,
    )
    ctx = ToolContext(
        token="Bearer very-secret-token",
        tool_bridge_url="http://client",
        user_id=1,
        session_id="audit-session",
        agent_name=agent.name,
        workspace_id="audit-session",
        workspace=workspace,
    )
    gateway = FakeGateway(
        [
            ("", [{"name": "terminal", "arguments": {"command": "echo audit-ok"}, "id": "t1"}]),
            ("完成", []),
        ]
    )

    result = await run(agent, [{"role": "user", "content": "执行"}], gateway, CONFIG, ctx)

    tool_calls = [event for event in result.events if event.kind == "tool_call"]
    assert tool_calls
    assert tool_calls[0].arguments["command"] == "echo audit-ok"

    tool_results = [event for event in result.events if event.kind == "tool_result"]
    assert tool_results
    assert tool_results[0].ok is True
    assert "audit-ok" in tool_results[0].text
    assert "exit" in tool_results[0].text.lower()

    dumped = " ".join(str(event.model_dump(mode="json")) for event in result.events)
    assert "very-secret-token" not in dumped
    assert "sk-secret" not in dumped
