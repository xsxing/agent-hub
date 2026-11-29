"""框架 pydantic 模型：校验、序列化与事件判别联合。"""

import pytest
from pydantic import TypeAdapter, ValidationError

from agent_runtime.framework.models import (
    Action,
    AgentResult,
    AgentSpec,
    AssistantMessageEvent,
    ErrorEvent,
    Event,
    FinishEvent,
    HandoffEvent,
    Observation,
    ToolBinding,
    ToolCallEvent,
    ToolResultEvent,
    ToolSpec,
    Usage,
    UserMessageEvent,
)


def test_action_and_observation_round_trip():
    action = Action(tool_name="list_resumes", arguments={"limit": 3}, tool_call_id="c1")
    assert action.model_dump() == {
        "tool_name": "list_resumes",
        "arguments": {"limit": 3},
        "tool_call_id": "c1",
    }
    observation = Observation(ok=True, text="[]", data=[])
    assert observation.model_dump() == {
        "ok": True,
        "text": "[]",
        "data": [],
        "meta": {},
    }


def test_models_forbid_extra_fields():
    with pytest.raises(ValidationError):
        Action(tool_name="x", arguments={}, tool_call_id="", unexpected=1)
    with pytest.raises(ValidationError):
        Observation(ok=True, text="x", unknown=True)


def test_tool_spec_to_openai():
    spec = ToolSpec(
        name="save_resume",
        description="保存简历",
        parameters={
            "type": "object",
            "properties": {"title": {"type": "string"}},
            "required": ["title"],
        },
    )
    assert spec.to_openai() == {
        "type": "function",
        "function": {
            "name": "save_resume",
            "description": "保存简历",
            "parameters": {
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
            },
        },
    }


def test_tool_spec_default_parameters_is_object_schema():
    spec = ToolSpec(name="ping", description="ping")
    assert spec.parameters == {"type": "object", "properties": {}}
    assert spec.destructive is False


def test_agent_spec_defaults_and_validation():
    spec = AgentSpec(name="chat", title="聊天", system_prompt="你好")
    assert spec.max_loops == 8
    assert spec.history_limit == 40
    assert spec.temperature == 0.3
    assert spec.enabled is True
    assert spec.workspace_tools is False

    with pytest.raises(ValidationError):
        AgentSpec(name="bad name", title="x", system_prompt="x")
    with pytest.raises(ValidationError):
        AgentSpec(name="x", title="x", system_prompt="x", max_loops=0)
    with pytest.raises(ValidationError):
        AgentSpec(name="x", title="x", system_prompt="x", temperature=3)


def test_tool_binding_deny_wins_over_allow():
    binding = ToolBinding(allow=frozenset({"a", "b"}), deny=frozenset({"b"}))
    assert binding.allowed("a") is True
    assert binding.allowed("b") is False
    assert binding.allowed("c") is False

    unrestricted = ToolBinding()
    assert unrestricted.allowed("anything") is True


def test_event_union_round_trip():
    base = {"session_id": "s1", "run_id": "r1", "agent": "resume"}
    events = [
        UserMessageEvent(content="你好", **base),
        AssistantMessageEvent(content="你好呀", **base),
        ToolCallEvent(tool_name="list_resumes", arguments={}, tool_call_id="c1", **base),
        ToolResultEvent(
            tool_name="list_resumes", tool_call_id="c1", ok=True, text="[]", **base
        ),
        ErrorEvent(error_kind="api", message="boom", **base),
        FinishEvent(stop_reason="completed", usage=Usage(total_tokens=3), **base),
        HandoffEvent(from_agent="planner", to_agent="executor", reason="执行", **base),
    ]
    adapter = TypeAdapter(list[Event])
    dumped = [event.model_dump(mode="json") for event in events]
    parsed = adapter.validate_python(dumped)
    assert [event.kind for event in parsed] == [event.kind for event in events]
    assert isinstance(parsed[0], UserMessageEvent)
    assert isinstance(parsed[6], HandoffEvent)


def test_agent_result_serialization():
    result = AgentResult(
        reply="完成",
        executed_tools=["list_resumes"],
        events=[
            FinishEvent(
                session_id="s1",
                run_id="r1",
                agent="resume",
                stop_reason="completed",
            )
        ],
        stop_reason="completed",
        metrics=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15, llm_calls=1),
    )
    data = result.model_dump(mode="json")
    assert data["reply"] == "完成"
    assert data["events"][0]["kind"] == "finish"
    assert data["metrics"]["total_tokens"] == 15
    assert AgentResult.model_validate(data).stop_reason == "completed"
