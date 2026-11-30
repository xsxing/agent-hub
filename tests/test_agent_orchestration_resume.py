"""编排审批恢复后的父 agent 收尾。"""

from types import SimpleNamespace

from agent_runtime.framework import orchestration
from agent_runtime.framework.llm import LLMConfig
from agent_runtime.framework.models import AgentResult, AgentSpec
from agent_runtime.framework.orchestration import (
    _base_thread_from,
    _resume_target,
)
from agent_runtime.framework.tools import ToolContext
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage


class _FakeSaver:
    async def aget_tuple(self, config):
        return SimpleNamespace(
            checkpoint={
                "channel_values": {
                    "messages": [
                        HumanMessage(content="规划任务"),
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "delegate",
                                    "args": {"target_name": "executor", "task": "执行"},
                                    "id": "call-1",
                                }
                            ],
                        ),
                    ],
                    "summary": {},
                    "run_id": "run-1",
                    "session_id": "session-1",
                    "agent": "planning",
                    "cancel_requested": False,
                    "phase": "loop",
                    "loop_iterations": 0,
                    "pending_tool_calls": [],
                    "metrics": {},
                    "executed_tools": [],
                    "last_text": "",
                    "reply": None,
                    "stop_reason": None,
                    "finished": False,
                    "approval": None,
                }
            }
        )


def test_resume_target_parses_child_thread():
    planning = AgentSpec(name="planning", title="规划", system_prompt="s")
    executor = AgentSpec(name="executor", title="执行", system_prompt="s")
    thread = "base-thread:executor:1:run-1:1"

    assert _base_thread_from(thread) == "base-thread"
    target, depth = _resume_target(planning, {"executor": executor}, thread, "base-thread")
    assert target.name == "executor"
    assert depth == 1

    target, depth = _resume_target(planning, {"executor": executor}, "base-thread", "base-thread")
    assert target.name == "planning"
    assert depth == 0


async def test_finalize_orchestration_injects_child_result(monkeypatch):
    captured = {}

    async def fake_orchestrated(agent, messages, gateway, config, ctx, registry, **kwargs):
        captured["state"] = kwargs["input_state"]
        captured["thread"] = kwargs["thread_id"]
        captured["registry"] = registry
        return AgentResult(reply="父 agent 汇总完成", stop_reason="completed")

    monkeypatch.setattr(orchestration, "run_orchestrated", fake_orchestrated)

    agent = AgentSpec(name="planning", title="规划", system_prompt="system")
    executor = AgentSpec(name="executor", title="执行", system_prompt="system")
    result = await orchestration._finalize_orchestration(
        agent,
        gateway=object(),
        config=LLMConfig(provider="custom", base_url="", api_key="", model="m"),
        ctx=ToolContext(
            token="t",
            tool_bridge_url="http://bridge",
            user_id=1,
            session_id="s",
            agent_name="planning",
        ),
        registry={"executor": executor},
        checkpointer=_FakeSaver(),
        base_thread="thread-1",
        run_id="run-1",
        event_sink=None,
        child_reply="子 agent 执行完成",
    )

    assert result is not None
    assert result.reply == "父 agent 汇总完成"
    assert captured["thread"] == "thread-1:final:run-1"
    assert captured["registry"]["executor"].name == "executor"
    last = captured["state"]["messages"][-1]
    assert isinstance(last, ToolMessage)
    assert last.content == "子 agent 执行完成"
    assert last.tool_call_id == "call-1"
    assert captured["state"]["pending_tool_calls"] == []
