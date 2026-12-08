"""统一 agent API：注册表、通用端点、事件回放、取消与用量。"""

import json

import pytest
from agent_runtime.app import _cache_reset_reasons, create_app
from agent_runtime.framework.llm import FakeGateway, LLMResponse
from agent_runtime.framework.models import Observation, ToolSpec
from agent_runtime.framework.persistence import RunStore
from agent_runtime.framework.presets import resume as resume_preset
from agent_runtime.framework.tools import RestMcpProxySource
from agent_runtime.history import create_session, list_messages
from agent_runtime.workspaces.service import ensure_default_workspace_id
from asgi_lifespan import LifespanManager

from tests.asgi_utils import async_client
from tests.conftest import login, register


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def parse_sse(body):
    """解析 SSE 响应体为 [(event_name, data_dict)]；忽略心跳注释。"""
    frames = []
    for block in body.split("\n\n"):
        block = block.strip()
        if not block or block.startswith(":"):
            continue
        event = "message"
        data_lines = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].lstrip())
        if data_lines:
            frames.append((event, json.loads("\n".join(data_lines))))
    return frames


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
async def token(client):
    await register(client, "apiagentuser")
    return (await login(client, "apiagentuser"))["access_token"]


@pytest.fixture
async def token_b(client):
    await register(client, "apiagentother")
    return (await login(client, "apiagentother"))["access_token"]


def _text_reply(fake, text):
    fake.script.append((text, []))


def _patch_rest_source(monkeypatch, specs, observation=None):
    """把 REST 工具源替换成内存实现，避免真实 Tool Bridge 网络依赖。"""

    async def list_specs(self, ctx):
        return list(specs)

    async def execute(self, spec, args, ctx):
        return observation or Observation(ok=True, text="[]", data=[])

    monkeypatch.setattr(RestMcpProxySource, "list_specs", list_specs)
    monkeypatch.setattr(RestMcpProxySource, "execute", execute)


async def test_list_agents(agent_client, token, monkeypatch):
    _patch_rest_source(
        monkeypatch,
        [
            ToolSpec(name="list_resumes", description="列出简历"),
            ToolSpec(name="delete_resume", description="删除简历", destructive=True),
        ],
    )
    response = await agent_client.get("/api/agents", headers=auth(token))
    assert response.status_code == 200
    agents = {item["name"]: item for item in response.json()}
    assert {"chat", "resume", "general"} <= set(agents)
    assert "save_resume" in agents["resume"]["tools"]
    assert "list_resumes" in agents["general"]["tools"]
    assert "delete_resume" not in agents["general"]["tools"]
    assert agents["chat"]["tools"] == []


async def test_generic_chat_endpoint_persists_messages_and_events(
    agent_client, agent_gateway, token
):
    _text_reply(agent_gateway, "通用回复")
    first = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["reply"] == "通用回复"
    sid = body["session_id"]

    messages = await agent_client.get(f"/api/agents/chat/chat/{sid}/messages", headers=auth(token))
    assert [(row["role"], row["content"]) for row in messages.json()] == [
        ("user", "你好"),
        ("assistant", "通用回复"),
    ]

    events = await agent_client.get(f"/api/agents/chat/chat/{sid}/events", headers=auth(token))
    kinds = [event["kind"] for event in events.json()]
    assert kinds == ["user_message", "assistant_message", "finish", "checkpoint_created"]
    finish = next(event for event in events.json() if event["kind"] == "finish")
    assert finish["stop_reason"] == "completed"


async def test_generic_endpoint_unknown_agent_404(agent_client, token):
    response = await agent_client.post(
        "/api/agents/nope/chat", json={"message": "hi"}, headers=auth(token)
    )
    assert response.status_code == 404


async def test_generic_endpoint_session_kind_isolation(agent_client, agent_gateway, token):
    _text_reply(agent_gateway, "聊天回复")
    sid = (
        await agent_client.post(
            "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
        )
    ).json()["session_id"]

    response = await agent_client.get(
        f"/api/agents/resume/chat/{sid}/messages", headers=auth(token)
    )
    assert response.status_code == 404


async def test_resume_generic_endpoint_suggested_actions(
    agent_client, agent_gateway, token, monkeypatch
):
    agent_gateway.script.append(
        ("", [{"name": "save_resume", "arguments": {"title": "t", "content": "c"}, "id": "1"}])
    )
    agent_gateway.script.append(("已保存这份简历。", []))

    async def saved(name, args, tok, url):
        return True, {"id": 1}

    monkeypatch.setattr(resume_preset, "call_mcp_tool", saved)

    response = await agent_client.post(
        "/api/agents/resume/chat", json={"message": "保存简历"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    pending = response.json()
    assert pending["status"] == "requires_approval"
    sid = pending["session_id"]
    approval_id = pending["approval"]["id"]

    decided = await agent_client.post(
        f"/api/agents/resume/chat/{sid}/approvals/{approval_id}",
        json={"decision": "approve"},
        headers=auth(token),
    )
    assert decided.status_code == 200, decided.text
    body = decided.json()
    assert body["status"] == "completed"
    actions = [item["action"] for item in body["suggested_actions"]]
    assert actions == ["cover_letter", "tailor_company"]


async def test_general_agent_can_call_tool_and_denies_destructive(
    agent_client, agent_gateway, token, monkeypatch
):
    _patch_rest_source(
        monkeypatch,
        [
            ToolSpec(name="list_resumes", description="列出简历"),
            ToolSpec(name="delete_resume", description="删除简历", destructive=True),
        ],
        Observation(ok=True, text='[{"title":"旧简历"}]', data=[{"title": "旧简历"}]),
    )
    agent_gateway.script.append(("", [{"name": "list_resumes", "arguments": {}, "id": "1"}]))
    agent_gateway.script.append(("你有一份旧简历。", []))

    response = await agent_client.post(
        "/api/agents/general/chat", json={"message": "我有简历吗"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    assert response.json()["reply"] == "你有一份旧简历。"

    tool_names = [item["function"]["name"] for item in agent_gateway.seen[0]["tools"]]
    assert "list_resumes" in tool_names
    assert "delete_resume" not in tool_names
    tool_messages = [m for m in agent_gateway.seen[1]["messages"] if m["role"] == "tool"]
    assert tool_messages[-1]["content"] == '[{"title":"旧简历"}]'


async def test_planning_endpoint_delegates_to_executor(
    agent_client, agent_gateway, token, monkeypatch
):
    _patch_rest_source(monkeypatch, [ToolSpec(name="list_resumes", description="列出简历")])
    agent_gateway.script.append(
        ("", [{"name": "delegate", "arguments": {"agent": "executor", "task": "做"}, "id": "d1"}])
    )
    agent_gateway.script.append(("执行结果", []))
    agent_gateway.script.append(("计划完成", []))

    response = await agent_client.post(
        "/api/agents/planning/chat", json={"message": "请规划并执行"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    sid = response.json()["session_id"]
    assert response.json()["reply"] == "计划完成"

    events = await agent_client.get(f"/api/agents/planning/chat/{sid}/events", headers=auth(token))
    body = events.json()
    assert any(event["agent"] == "executor" for event in body)
    assert any(event["agent"] == "executor" and event.get("parent_run_id") for event in body)


async def test_workspace_tools_gated_by_env_and_preset(
    monkeypatch, tmp_path, live_server, agent_database_url, agent_gateway, client
):
    _patch_rest_source(monkeypatch, [])
    monkeypatch.setenv("AGENT_WORKSPACE_TOOLS_ENABLED", "true")
    monkeypatch.setenv("AGENT_WORKSPACE_SANDBOX_URL", "http://sandbox:8000")
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    app = create_app(llm_gateway=agent_gateway)

    await register(client, "wsagent")
    token = (await login(client, "wsagent"))["access_token"]

    async with LifespanManager(app):
        async with async_client(app) as test_client:
            agent_gateway.script.append(("ok", []))
            response = await test_client.post(
                "/api/agents/general/chat", json={"message": "hi"}, headers=auth(token)
            )
            assert response.status_code == 200, response.text
            general_tools = [item["function"]["name"] for item in agent_gateway.seen[0]["tools"]]
            assert {"terminal", "file_editor", "glob", "grep"} <= set(general_tools)

            agent_gateway.script.append(("ok", []))
            response = await test_client.post(
                "/api/agents/chat/chat", json={"message": "hi"}, headers=auth(token)
            )
            assert response.status_code == 200, response.text
            chat_tools = [
                item["function"]["name"] for item in agent_gateway.seen[-1]["tools"] or []
            ]
            assert {"terminal", "file_editor", "glob", "grep"} <= set(chat_tools)

            agent_gateway.script.append(("ok", []))
            response = await test_client.post(
                "/api/agents/resume/chat", json={"message": "hi"}, headers=auth(token)
            )
            assert response.status_code == 200, response.text
            resume_tools = [
                item["function"]["name"] for item in agent_gateway.seen[-1]["tools"] or []
            ]
            assert {"terminal", "file_editor", "glob", "grep"} <= set(resume_tools)


async def test_events_are_owner_only_and_paginated(agent_client, agent_gateway, token, token_b):
    _text_reply(agent_gateway, "第一轮")
    _text_reply(agent_gateway, "第二轮")
    sid = (
        await agent_client.post(
            "/api/agents/chat/chat", json={"message": "一"}, headers=auth(token)
        )
    ).json()["session_id"]
    await agent_client.post(
        "/api/agents/chat/chat",
        json={"session_id": sid, "message": "二"},
        headers=auth(token),
    )

    first_page = (
        await agent_client.get(f"/api/agents/chat/chat/{sid}/events?limit=2", headers=auth(token))
    ).json()
    assert len(first_page) == 2
    after = first_page[-1]["id"]
    second_page = (
        await agent_client.get(
            f"/api/agents/chat/chat/{sid}/events?after_id={after}&limit=2",
            headers=auth(token),
        )
    ).json()
    ids = [event["id"] for event in first_page + second_page]
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)

    other = await agent_client.get(f"/api/agents/chat/chat/{sid}/events", headers=auth(token_b))
    assert other.status_code == 404


async def test_cancel_endpoint_idempotent_and_running(agent_client, agent_db, token):
    workspace_id = await ensure_default_workspace_id(1, agent_db)
    sid = await create_session(1, "chat", workspace_id, session=agent_db)
    run_id = await RunStore(agent_db).start(sid, "chat")
    assert run_id

    first = await agent_client.post(f"/api/agents/chat/chat/{sid}/cancel", headers=auth(token))
    assert first.status_code == 200
    assert first.json()["cancelled"] is True

    second = await agent_client.post(f"/api/agents/chat/chat/{sid}/cancel", headers=auth(token))
    assert second.status_code == 200
    assert second.json()["cancelled"] is False


async def test_usage_endpoint(agent_client, agent_gateway, token):
    _text_reply(agent_gateway, "回复")
    sid = (
        await agent_client.post(
            "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
        )
    ).json()["session_id"]

    response = await agent_client.get(f"/api/agents/chat/chat/{sid}/usage", headers=auth(token))
    assert response.status_code == 200
    body = response.json()
    assert body["runs"] == 1
    assert body["llm_calls"] >= 1


async def test_usage_endpoint_reports_cache_metrics(agent_client, agent_gateway, token):
    agent_gateway.script.append(
        LLMResponse(
            content="回复",
            usage={
                "prompt_tokens": 100,
                "completion_tokens": 10,
                "total_tokens": 110,
                "cache_hit_tokens": 40,
                "cache_miss_tokens": 60,
            },
            cost=0.01,
            cost_basis="cache_aware",
            latency_ms=1.0,
        )
    )
    sid = (
        await agent_client.post(
            "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
        )
    ).json()["session_id"]

    response = await agent_client.get(f"/api/agents/chat/chat/{sid}/usage", headers=auth(token))
    assert response.status_code == 200
    body = response.json()
    assert body["cache_hit_tokens"] == 40
    assert body["cache_miss_tokens"] == 60
    assert body["cache_write_tokens"] == 0
    assert body["cache_hit_rate"] == pytest.approx(0.4)
    assert body["cost_basis"] == "cache_aware"
    assert body["cache_reset_reasons"] == {}


async def test_history_is_append_only_across_turns(agent_client, agent_gateway, token):
    _text_reply(agent_gateway, "第一轮回复")
    first = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "第一轮"}, headers=auth(token)
    )
    sid = first.json()["session_id"]

    _text_reply(agent_gateway, "第二轮回复")
    second = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "第二轮", "session_id": sid},
        headers=auth(token),
    )
    assert second.status_code == 200

    assert len(agent_gateway.seen) >= 2
    first_messages = agent_gateway.seen[0]["messages"]
    second_messages = agent_gateway.seen[1]["messages"]
    # 第二轮输入必须包含第一轮完整输入作为前缀，且只追加新消息。
    assert second_messages[: len(first_messages)] == first_messages
    assert second_messages[-1]["role"] == "user"
    assert second_messages[-1]["content"] == "第二轮"


async def test_new_turn_does_not_reuse_previous_reasoning(
    agent_client, agent_gateway, agent_db, token
):
    """新的一轮必须从空 reasoning 开始，不能继承上一轮。"""
    agent_gateway.script.append(LLMResponse(content="第一轮回复", reasoning="第一轮思考"))
    first = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "第一轮"}, headers=auth(token)
    )
    sid = first.json()["session_id"]

    agent_gateway.script.append(LLMResponse(content="第二轮回复", reasoning=""))
    second = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "第二轮", "session_id": sid},
        headers=auth(token),
    )
    assert second.status_code == 200

    await agent_db.rollback()
    rows = await list_messages(sid, session=agent_db)
    assistant_rows = [row for row in rows if row["role"] == "assistant"]
    assert len(assistant_rows) == 2
    assert assistant_rows[0]["reasoning"] == "第一轮思考"
    assert not assistant_rows[1].get("reasoning")


async def test_run_metrics_omit_cache_keys_when_not_reported(
    agent_client, agent_gateway, agent_db, token
):
    _text_reply(agent_gateway, "回复")
    sid = (
        await agent_client.post(
            "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
        )
    ).json()["session_id"]

    await agent_db.rollback()
    row = await RunStore(agent_db).get(sid)
    assert row is not None
    metrics = row["metrics"] or {}
    for key in (
        "cache_hit_tokens",
        "cache_miss_tokens",
        "cache_write_tokens",
        "cost_basis",
    ):
        assert key not in metrics


def test_cache_reset_reasons_compares_known_diagnostics_only():
    assert _cache_reset_reasons(None, {}) == []
    # 旧运行缺诊断字段时不猜测。
    assert _cache_reset_reasons({}, {"prefix_signature": "new"}) == []

    previous = {
        "prefix_signature": "old-prefix",
        "memory_signature": "old-memory",
        "model": "deepseek-chat",
        "provider": "deepseek",
    }
    current = {
        "prefix_signature": "new-prefix",
        "memory_signature": "new-memory",
        "model": "deepseek-reasoner",
        "provider": "deepseek",
    }
    assert _cache_reset_reasons(previous, current) == [
        "prefix_changed",
        "memory_changed",
        "model_changed",
    ]

    # 空 memory 签名与非空签名之间同样是一次变化。
    assert _cache_reset_reasons({"memory_signature": ""}, {"memory_signature": "present"}) == [
        "memory_changed"
    ]


async def test_sync_chat_returns_reasoning_and_persists_it(agent_client, agent_gateway, token):
    agent_gateway.script.append(LLMResponse(content="正文回复", reasoning="先分析问题，再给出结论"))
    response = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] == "正文回复"
    assert body["reasoning"] == "先分析问题，再给出结论"

    messages = await agent_client.get(
        f"/api/agents/chat/chat/{body['session_id']}/messages", headers=auth(token)
    )
    rows = [(row["role"], row["content"], row["reasoning"]) for row in messages.json()]
    assert rows == [
        ("user", "你好", None),
        ("assistant", "正文回复", "先分析问题，再给出结论"),
    ]
    # 思考内容不得混入正文
    assert "先分析问题" not in body["reply"]


async def test_sync_chat_redacts_credentials_in_reasoning(agent_client, agent_gateway, token):
    agent_gateway.script.append(
        LLMResponse(
            content="好的",
            reasoning="请求头 Authorization: Bearer abcdefghijklmnop 且 key=sk-live123456789",
        )
    )
    response = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "hi"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "abcdefghijklmnop" not in body["reasoning"]
    assert "live123456789" not in body["reasoning"]
    assert "[REDACTED]" in body["reasoning"]

    messages = await agent_client.get(
        f"/api/agents/chat/chat/{body['session_id']}/messages", headers=auth(token)
    )
    stored = messages.json()[1]["reasoning"]
    assert "abcdefghijklmnop" not in stored
    assert "live123456789" not in stored
    assert "[REDACTED]" in stored


async def test_stream_emits_reasoning_events_and_done_payload(agent_client, agent_gateway, token):
    agent_gateway.script.append(LLMResponse(content="流式正文", reasoning="流式思考过程"))
    response = await agent_client.post(
        "/api/agents/chat/chat/stream", json={"message": "你好"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text

    events = parse_sse(response.text)
    reasoning_events = [data for name, data in events if name == "reasoning"]
    assert "".join(data["text"] for data in reasoning_events) == "流式思考过程"
    assert all(data["agent"] == "chat" for data in reasoning_events)

    deltas = [data["text"] for name, data in events if name == "delta"]
    assert "".join(deltas) == "流式正文"
    assert "流式思考过程" not in "".join(deltas)

    done = next(data for name, data in events if name == "done")
    assert done["reply"] == "流式正文"
    assert done["reasoning"] == "流式思考过程"


async def test_stream_done_reasoning_redacts_credentials(agent_client, agent_gateway, token):
    agent_gateway.script.append(LLMResponse(content="ok", reasoning="Bearer abcdefghijklmnop"))
    response = await agent_client.post(
        "/api/agents/chat/chat/stream", json={"message": "hi"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text

    events = parse_sse(response.text)
    done = next(data for name, data in events if name == "done")
    assert "abcdefghijklmnop" not in done["reasoning"]
    assert "[REDACTED]" in done["reasoning"]
