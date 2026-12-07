"""框架 pydantic 模型：校验、序列化与事件判别联合。"""

import pytest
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
from pydantic import TypeAdapter, ValidationError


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
        ToolResultEvent(tool_name="list_resumes", tool_call_id="c1", ok=True, text="[]", **base),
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


# ---------------------------------------------------------------------------
# 工作区 ORM（设计 D2/D7）
# ---------------------------------------------------------------------------


def test_workspace_orm_definition():
    from agent_runtime.models import Workspace
    from sqlalchemy import UniqueConstraint

    table = Workspace.__table__
    assert table.name == "workspaces"
    assert {column.name for column in table.columns} == {
        "id",
        "user_id",
        "name",
        "is_default",
        "created_at",
        "updated_at",
    }
    assert table.c.id.primary_key is True
    assert table.c.user_id.nullable is False
    assert table.c.name.nullable is False
    assert table.c.is_default.nullable is False
    assert table.c.is_default.server_default is not None

    unique_names = {
        constraint.name
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert "uq_workspaces_user_name" in unique_names

    indexes = {index.name: index for index in table.indexes}
    default_index = indexes["uq_workspaces_default_per_user"]
    assert default_index.unique is True
    assert [column.name for column in default_index.columns] == ["user_id"]
    assert default_index.dialect_options["postgresql"]["where"] is not None


def test_chat_session_workspace_definition_and_as_dict():
    from agent_runtime.models import ChatSession

    table = ChatSession.__table__
    assert "workspace_id" in table.c
    assert "updated_at" in table.c
    assert table.c.workspace_id.nullable is False
    assert table.c.updated_at.nullable is False

    foreign_keys = list(table.c.workspace_id.foreign_keys)
    assert len(foreign_keys) == 1
    assert foreign_keys[0].column.table.name == "workspaces"
    assert foreign_keys[0].ondelete == "CASCADE"

    indexes = {index.name: index for index in table.indexes}
    workspace_index = indexes["ix_sessions_workspace_updated"]
    assert [column.name for column in workspace_index.columns] == [
        "workspace_id",
        "updated_at",
    ]

    row = ChatSession(session_id="s-1", user_id=7, kind="chat", workspace_id="w-1")
    data = row.as_dict()
    assert data["workspace_id"] == "w-1"
    assert "updated_at" in data


def test_chat_session_title_is_nullable_and_serialized():
    from agent_runtime.models import ChatSession
    from sqlalchemy import Text

    table = ChatSession.__table__
    assert "title" in table.c
    assert table.c.title.nullable is True
    assert isinstance(table.c.title.type, Text)

    without_title = ChatSession(session_id="s-1", user_id=7, kind="chat", workspace_id="w-1")
    assert without_title.as_dict()["title"] is None

    titled = ChatSession(
        session_id="s-2",
        user_id=7,
        kind="chat",
        workspace_id="w-1",
        title="AI 标题",
    )
    assert titled.as_dict()["title"] == "AI 标题"


def test_chat_session_web_search_flag_defaults_false_and_serialized():
    from agent_runtime.models import ChatSession
    from sqlalchemy import Boolean

    table = ChatSession.__table__
    assert "web_search_enabled" in table.c
    assert table.c.web_search_enabled.nullable is False
    assert isinstance(table.c.web_search_enabled.type, Boolean)
    assert table.c.web_search_enabled.server_default is not None

    row = ChatSession(
        session_id="s-1",
        user_id=7,
        kind="chat",
        workspace_id="w-1",
        web_search_enabled=False,
    )
    assert row.as_dict()["web_search_enabled"] is False

    enabled = ChatSession(
        session_id="s-2",
        user_id=7,
        kind="chat",
        workspace_id="w-1",
        web_search_enabled=True,
    )
    assert enabled.as_dict()["web_search_enabled"] is True


def test_web_search_capability_only_on_chat_and_resume_presets():
    from agent_runtime.framework.presets.chat import CHAT_AGENT
    from agent_runtime.framework.presets.general import GENERAL_AGENT
    from agent_runtime.framework.presets.planning import (
        EXECUTOR_AGENT,
        PLANNER_AGENT,
        PLANNING_AGENT,
    )
    from agent_runtime.framework.presets.resume import RESUME_AGENT

    assert CHAT_AGENT.web_search_enabled is True
    assert RESUME_AGENT.web_search_enabled is True
    assert GENERAL_AGENT.web_search_enabled is False
    assert PLANNER_AGENT.web_search_enabled is False
    assert EXECUTOR_AGENT.web_search_enabled is False
    assert PLANNING_AGENT.web_search_enabled is False


def test_chat_session_web_search_provider_is_nullable_and_serialized():
    from agent_runtime.models import ChatSession
    from sqlalchemy import Text

    table = ChatSession.__table__
    assert "web_search_provider" in table.c
    assert table.c.web_search_provider.nullable is True
    assert isinstance(table.c.web_search_provider.type, Text)

    row = ChatSession(
        session_id="s-1",
        user_id=7,
        kind="chat",
        workspace_id="w-1",
        web_search_provider="tavily",
    )
    assert row.as_dict()["web_search_provider"] == "tavily"

    auto = ChatSession(session_id="s-2", user_id=7, kind="chat", workspace_id="w-1")
    assert auto.as_dict()["web_search_provider"] is None
