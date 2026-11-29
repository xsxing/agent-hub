"""统一 agent API：注册表、通用端点、事件回放、取消与用量。"""

import pytest

from agent_runtime import resume_agent
from agent_runtime.app import create_app
from agent_runtime.framework.models import Observation, ToolSpec
from agent_runtime.framework.persistence import RunStore
from agent_runtime.framework.tools import RestMcpProxySource
from agent_runtime.history import create_session
from tests.conftest import login, register


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def agent_deepseek():
    """脚本化 fake：按序弹出 (content, tool_calls)，记录 messages/tools。"""
    seen = []
    script = []

    def fake(messages, tools=None, temperature=0.3, session_override=None):
        seen.append({"messages": list(messages), "tools": tools, "override": session_override})
        return script.pop(0)

    fake.seen = seen
    fake.script = script
    return fake


@pytest.fixture
def token(client):
    register(client, "apiagentuser")
    return login(client, "apiagentuser")["access_token"]


@pytest.fixture
def token_b(client):
    register(client, "apiagentother")
    return login(client, "apiagentother")["access_token"]


def _text_reply(fake, text):
    fake.script.append((text, []))


def _patch_rest_source(monkeypatch, specs, observation=None):
    """把 REST 工具源替换成内存实现，避免真实Tool Bridge网络依赖。"""
    monkeypatch.setattr(RestMcpProxySource, "list_specs", lambda self, ctx: list(specs))
    monkeypatch.setattr(
        RestMcpProxySource,
        "execute",
        lambda self, spec, args, ctx: observation
        or Observation(ok=True, text="[]", data=[]),
    )


def test_list_agents(agent_client, token, monkeypatch):
    _patch_rest_source(
        monkeypatch,
        [
            ToolSpec(name="list_resumes", description="列出简历"),
            ToolSpec(name="delete_resume", description="删除简历", destructive=True),
        ],
    )
    response = agent_client.get("/api/agents", headers=auth(token))
    assert response.status_code == 200
    agents = {item["name"]: item for item in response.get_json()}
    assert {"chat", "resume", "general"} <= set(agents)
    assert "save_resume" in agents["resume"]["tools"]
    assert "list_resumes" in agents["general"]["tools"]
    # 默认 deny 破坏性工具
    assert "delete_resume" not in agents["general"]["tools"]
    assert agents["chat"]["tools"] == []


def test_generic_chat_endpoint_persists_messages_and_events(agent_client, agent_deepseek, token):
    _text_reply(agent_deepseek, "通用回复")
    first = agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
    )
    assert first.status_code == 200, first.data
    body = first.get_json()
    assert body["reply"] == "通用回复"
    sid = body["session_id"]

    messages = agent_client.get(
        f"/api/agents/chat/chat/{sid}/messages", headers=auth(token)
    ).get_json()
    assert [(row["role"], row["content"]) for row in messages] == [
        ("user", "你好"),
        ("assistant", "通用回复"),
    ]

    events = agent_client.get(
        f"/api/agents/chat/chat/{sid}/events", headers=auth(token)
    ).get_json()
    kinds = [event["kind"] for event in events]
    assert kinds == ["user_message", "assistant_message", "finish"]
    assert events[-1]["stop_reason"] == "completed"


def test_generic_endpoint_unknown_agent_404(agent_client, token):
    response = agent_client.post(
        "/api/agents/nope/chat", json={"message": "hi"}, headers=auth(token)
    )
    assert response.status_code == 404


def test_generic_endpoint_session_kind_isolation(agent_client, agent_deepseek, token):
    _text_reply(agent_deepseek, "聊天回复")
    sid = agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
    ).get_json()["session_id"]

    response = agent_client.get(
        f"/api/agents/resume/chat/{sid}/messages", headers=auth(token)
    )
    assert response.status_code == 404


def test_resume_generic_endpoint_suggested_actions(
    agent_client, agent_deepseek, token, monkeypatch
):
    agent_deepseek.script.append(
        ("", [{"name": "save_resume", "arguments": {"title": "t", "content": "c"}, "id": "1"}])
    )
    agent_deepseek.script.append(("已保存这份简历。", []))
    monkeypatch.setattr(
        resume_agent, "call_mcp_tool", lambda name, args, tok, url: (True, {"id": 1})
    )

    response = agent_client.post(
        "/api/agents/resume/chat", json={"message": "保存简历"}, headers=auth(token)
    )
    assert response.status_code == 200, response.data
    actions = [item["action"] for item in response.get_json()["suggested_actions"]]
    assert actions == ["cover_letter", "tailor_company"]


def test_general_agent_can_call_tool_and_denies_destructive(
    agent_client, agent_deepseek, token, monkeypatch
):
    _patch_rest_source(
        monkeypatch,
        [
            ToolSpec(name="list_resumes", description="列出简历"),
            ToolSpec(name="delete_resume", description="删除简历", destructive=True),
        ],
        Observation(ok=True, text='[{"title":"旧简历"}]', data=[{"title": "旧简历"}]),
    )
    agent_deepseek.script.append(
        ("", [{"name": "list_resumes", "arguments": {}, "id": "1"}])
    )
    agent_deepseek.script.append(("你有一份旧简历。", []))

    response = agent_client.post(
        "/api/agents/general/chat", json={"message": "我有简历吗"}, headers=auth(token)
    )
    assert response.status_code == 200, response.data
    assert response.get_json()["reply"] == "你有一份旧简历。"

    tool_names = [
        item["function"]["name"]
        for item in agent_deepseek.seen[0]["tools"]
    ]
    assert "list_resumes" in tool_names
    assert "delete_resume" not in tool_names
    tool_messages = [m for m in agent_deepseek.seen[1]["messages"] if m["role"] == "tool"]
    assert tool_messages[-1]["content"] == '[{"title":"旧简历"}]'


def test_planning_endpoint_delegates_to_executor(
    agent_client, agent_deepseek, token, monkeypatch
):
    _patch_rest_source(
        monkeypatch, [ToolSpec(name="list_resumes", description="列出简历")]
    )
    agent_deepseek.script.append(
        ("", [{"name": "delegate", "arguments": {"agent": "executor", "task": "做"}, "id": "d1"}])
    )
    agent_deepseek.script.append(("执行结果", []))
    agent_deepseek.script.append(("计划完成", []))

    response = agent_client.post(
        "/api/agents/planning/chat", json={"message": "请规划并执行"}, headers=auth(token)
    )
    assert response.status_code == 200, response.data
    sid = response.get_json()["session_id"]
    assert response.get_json()["reply"] == "计划完成"

    events = agent_client.get(
        f"/api/agents/planning/chat/{sid}/events", headers=auth(token)
    ).get_json()
    assert any(event["agent"] == "executor" for event in events)
    assert any(
        event["agent"] == "executor" and event.get("parent_run_id")
        for event in events
    )


def test_workspace_tools_gated_by_env_and_preset(
    monkeypatch, tmp_path, live_server, agent_database_url, agent_deepseek, client
):
    _patch_rest_source(monkeypatch, [])
    monkeypatch.setenv("AGENT_WORKSPACE_TOOLS_ENABLED", "true")
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    app = create_app(deepseek=agent_deepseek)
    test_client = app.test_client()

    register(client, "wsagent")
    token = login(client, "wsagent")["access_token"]

    agent_deepseek.script.append(("ok", []))
    response = test_client.post(
        "/api/agents/general/chat", json={"message": "hi"}, headers=auth(token)
    )
    assert response.status_code == 200, response.data
    general_tools = [item["function"]["name"] for item in agent_deepseek.seen[0]["tools"]]
    assert {"terminal", "file_editor", "glob", "grep"} <= set(general_tools)

    agent_deepseek.script.append(("ok", []))
    response = test_client.post(
        "/api/agents/chat/chat", json={"message": "hi"}, headers=auth(token)
    )
    assert response.status_code == 200, response.data
    chat_tools = [item["function"]["name"] for item in agent_deepseek.seen[-1]["tools"] or []]
    assert "terminal" not in chat_tools


def test_events_are_owner_only_and_paginated(agent_client, agent_deepseek, token, token_b):
    _text_reply(agent_deepseek, "第一轮")
    _text_reply(agent_deepseek, "第二轮")
    sid = agent_client.post(
        "/api/agents/chat/chat", json={"message": "一"}, headers=auth(token)
    ).get_json()["session_id"]
    agent_client.post(
        "/api/agents/chat/chat",
        json={"session_id": sid, "message": "二"},
        headers=auth(token),
    )

    first_page = agent_client.get(
        f"/api/agents/chat/chat/{sid}/events?limit=2", headers=auth(token)
    ).get_json()
    assert len(first_page) == 2
    after = first_page[-1]["id"]
    second_page = agent_client.get(
        f"/api/agents/chat/chat/{sid}/events?after_id={after}&limit=2",
        headers=auth(token),
    ).get_json()
    ids = [event["id"] for event in first_page + second_page]
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)

    other = agent_client.get(
        f"/api/agents/chat/chat/{sid}/events", headers=auth(token_b)
    )
    assert other.status_code == 404


def test_cancel_endpoint_idempotent_and_running(
    agent_client, agent_db, token
):
    sid = create_session(1, "chat", session=agent_db)
    run_id = RunStore(agent_db).start(sid, "chat")
    assert run_id

    first = agent_client.post(
        f"/api/agents/chat/chat/{sid}/cancel", headers=auth(token)
    )
    assert first.status_code == 200
    assert first.get_json()["cancelled"] is True

    second = agent_client.post(
        f"/api/agents/chat/chat/{sid}/cancel", headers=auth(token)
    )
    assert second.status_code == 200
    assert second.get_json()["cancelled"] is False


def test_usage_endpoint(agent_client, agent_deepseek, token):
    _text_reply(agent_deepseek, "回复")
    sid = agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
    ).get_json()["session_id"]

    response = agent_client.get(
        f"/api/agents/chat/chat/{sid}/usage", headers=auth(token)
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["runs"] == 1
    assert body["llm_calls"] >= 1
