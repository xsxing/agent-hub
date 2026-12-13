"""流式 agent 端点：SSE 事件、工具状态、审批、错误与持久化一致性。"""

import json

import pytest
from agent_runtime.framework.llm import LLMResponse
from agent_runtime.framework.models import Observation, ToolSpec
from agent_runtime.framework.persistence import RunStore
from agent_runtime.framework.presets import resume as resume_preset
from agent_runtime.framework.tools import RestMcpProxySource
from agent_runtime.history import create_session
from agent_runtime.workspaces.service import ensure_default_workspace_id

from tests.conftest import login, register
from tests.fakes import FakeGateway


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
async def token(client):
    await register(client, "streamuser")
    return (await login(client, "streamuser"))["access_token"]


@pytest.fixture
async def token_b(client):
    await register(client, "streamother")
    return (await login(client, "streamother"))["access_token"]


def parse_sse(body):
    """解析响应体为 [(event_name, data_dict)]；忽略心跳注释。"""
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


def _patch_rest_source(monkeypatch, specs, observation=None):
    async def list_specs(self, ctx):
        return list(specs)

    async def execute(self, spec, args, ctx):
        return observation or Observation(ok=True, text="[]", data=[])

    monkeypatch.setattr(RestMcpProxySource, "list_specs", list_specs)
    monkeypatch.setattr(RestMcpProxySource, "execute", execute)


async def test_stream_endpoint_deltas_and_done(agent_client, agent_gateway, token):
    agent_gateway.script.append(("这是流式回复内容", []))

    response = await agent_client.post(
        "/api/agents/chat/chat/stream", json={"message": "你好"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"

    events = parse_sse(response.text)
    meta = next(data for name, data in events if name == "meta")
    assert meta["session_id"] and meta["run_id"]
    deltas = [data["text"] for name, data in events if name == "delta"]
    assert len(deltas) > 1
    assert "".join(deltas) == "这是流式回复内容"

    done = next(data for name, data in events if name == "done")
    assert done["status"] == "completed"
    assert done["reply"] == "这是流式回复内容"
    sid = done["session_id"]

    # 流式路径确实使用了 gateway.stream_chat
    assert agent_gateway.stream_seen
    assert not agent_gateway.seen

    history = await agent_client.get(f"/api/agents/chat/chat/{sid}/messages", headers=auth(token))
    assert [(row["role"], row["content"]) for row in history.json()] == [
        ("user", "你好"),
        ("assistant", "这是流式回复内容"),
    ]


async def test_stream_tool_status(agent_client, agent_gateway, token, monkeypatch):
    _patch_rest_source(
        monkeypatch,
        [ToolSpec(name="list_resumes", description="列出简历")],
        Observation(ok=True, text='[{"title":"旧简历"}]', data=[{"title": "旧简历"}]),
    )
    agent_gateway.script.append(("", [{"name": "list_resumes", "arguments": {}, "id": "c1"}]))
    agent_gateway.script.append(("你有一份旧简历。", []))

    response = await agent_client.post(
        "/api/agents/general/chat/stream",
        json={"message": "我有简历吗"},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text

    events = parse_sse(response.text)
    statuses = [
        (
            data["tool"],
            data["phase"],
            data.get("ok"),
            data.get("trust"),
            data.get("source"),
        )
        for name, data in events
        if name == "tool_status"
    ]
    assert ("list_resumes", "start", None, None, None) in statuses
    assert ("list_resumes", "end", True, "untrusted", "mcp-rest") in statuses
    assert any(name == "done" for name, _ in events)


async def test_stream_emits_usage_event_without_money_fields(agent_client, agent_gateway, token):
    agent_gateway.script.append(
        LLMResponse(
            content="回复",
            usage={
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
                "cache_hit_tokens": 4,
                "cache_miss_tokens": 6,
            },
            latency_ms=1.0,
        )
    )

    response = await agent_client.post(
        "/api/agents/chat/chat/stream", json={"message": "你好"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text

    events = parse_sse(response.text)
    usage_events = [data for name, data in events if name == "usage"]
    assert len(usage_events) == 1
    usage = usage_events[0]
    assert usage["prompt_tokens"] == 10
    assert usage["completion_tokens"] == 5
    assert usage["total_tokens"] == 15
    assert usage["cache_hit_tokens"] == 4
    assert usage["cache_miss_tokens"] == 6
    assert usage["runs"] == 1
    assert "cost" not in usage
    assert "cost_basis" not in usage

    sid = next(data["session_id"] for name, data in events if name == "done")
    replay = await agent_client.get(f"/api/agents/chat/chat/{sid}/events", headers=auth(token))
    assert replay.status_code == 200
    assert all(event["kind"] != "usage" for event in replay.json())


async def test_stream_usage_event_accumulates_baseline_and_tool_rounds(
    agent_client, agent_gateway, token, monkeypatch
):
    _patch_rest_source(
        monkeypatch,
        [ToolSpec(name="list_resumes", description="列出简历")],
        Observation(ok=True, text='[{"title":"旧简历"}]', data=[{"title": "旧简历"}]),
    )
    agent_gateway.script.append(
        LLMResponse(
            content="第一轮",
            usage={"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
            latency_ms=1.0,
        )
    )
    first = await agent_client.post(
        "/api/agents/general/chat", json={"message": "第一轮"}, headers=auth(token)
    )
    sid = first.json()["session_id"]

    agent_gateway.script.append(
        LLMResponse(
            content="",
            tool_calls=[{"name": "list_resumes", "arguments": {}, "id": "c1"}],
            usage={"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            latency_ms=2.0,
        )
    )
    agent_gateway.script.append(
        LLMResponse(
            content="第二轮",
            usage={"prompt_tokens": 20, "completion_tokens": 3, "total_tokens": 23},
            latency_ms=3.0,
        )
    )

    response = await agent_client.post(
        "/api/agents/general/chat/stream",
        json={"message": "第二轮", "session_id": sid},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text

    events = parse_sse(response.text)
    usage_events = [data for name, data in events if name == "usage"]
    assert [(item["prompt_tokens"], item["completion_tokens"]) for item in usage_events] == [
        (15, 3),
        (35, 6),
    ]
    assert all(item["runs"] == 2 for item in usage_events)
    assert all("cost" not in item and "cost_basis" not in item for item in usage_events)

    replay = await agent_client.get(f"/api/agents/general/chat/{sid}/events", headers=auth(token))
    assert all(event["kind"] != "usage" for event in replay.json())


async def test_stream_approval_event(agent_client, agent_gateway, token, monkeypatch):
    agent_gateway.script.append(
        (
            "",
            [
                {
                    "name": "save_resume",
                    "arguments": {"title": "t", "content": "c"},
                    "id": "1",
                }
            ],
        )
    )

    async def saved(name, args, tok, url):
        return True, {"id": 1}

    monkeypatch.setattr(resume_preset, "call_mcp_tool", saved)

    response = await agent_client.post(
        "/api/agents/resume/chat/stream",
        json={"message": "保存简历"},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text

    events = parse_sse(response.text)
    terminal = [name for name, _ in events if name in ("approval", "done")]
    assert terminal == ["approval"]
    approval = next(data for name, data in events if name == "approval")
    assert approval["status"] == "requires_approval"
    assert approval["approval"]["tool"] == "save_resume"
    assert approval["approval"]["influenced_by_untrusted"] is False
    assert approval["approval"]["detail"]["kind"] == "generic"


async def test_stream_requires_auth_401(agent_client):
    response = await agent_client.post("/api/agents/chat/chat/stream", json={"message": "hi"})
    assert response.status_code == 401


async def test_stream_unknown_agent_404(agent_client, token):
    response = await agent_client.post(
        "/api/agents/nope/chat/stream", json={"message": "hi"}, headers=auth(token)
    )
    assert response.status_code == 404


async def test_stream_session_not_owned_404(agent_client, agent_gateway, token, token_b):
    agent_gateway.script.append(("ok", []))
    created = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
    )
    sid = created.json()["session_id"]

    response = await agent_client.post(
        "/api/agents/chat/chat/stream",
        json={"message": "hi", "session_id": sid},
        headers=auth(token_b),
    )
    assert response.status_code == 404


async def test_stream_session_busy_409(agent_client, agent_db, token):
    workspace_id = await ensure_default_workspace_id(1, agent_db)
    sid = await create_session(1, "chat", workspace_id, session=agent_db)
    await RunStore(agent_db).start(sid, "chat")

    response = await agent_client.post(
        "/api/agents/chat/chat/stream",
        json={"message": "hi", "session_id": sid},
        headers=auth(token),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "session_busy"


async def test_stream_matches_sync_persistence(agent_client, agent_gateway, token):
    agent_gateway.script.append(("同步回复", []))
    sync = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "同步"}, headers=auth(token)
    )
    sync_sid = sync.json()["session_id"]

    agent_gateway.script.append(("流式回复", []))
    stream = await agent_client.post(
        "/api/agents/chat/chat/stream", json={"message": "流式"}, headers=auth(token)
    )
    stream_sid = next(data["session_id"] for name, data in parse_sse(stream.text) if name == "done")

    async def kinds(sid):
        rows = await agent_client.get(f"/api/agents/chat/chat/{sid}/events", headers=auth(token))
        return [row["kind"] for row in rows.json()]

    assert await kinds(sync_sid) == await kinds(stream_sid)

    async def messages(sid):
        rows = await agent_client.get(f"/api/agents/chat/chat/{sid}/messages", headers=auth(token))
        return [(row["role"], row["content"]) for row in rows.json()]

    assert await messages(sync_sid) == [("user", "同步"), ("assistant", "同步回复")]
    assert await messages(stream_sid) == [("user", "流式"), ("assistant", "流式回复")]

    usage = await agent_client.get(f"/api/agents/chat/chat/{stream_sid}/usage", headers=auth(token))
    assert usage.status_code == 200
    assert usage.json()["runs"] == 1


async def test_stream_planning_passes_child_deltas(agent_client, agent_gateway, token, monkeypatch):
    _patch_rest_source(monkeypatch, [])
    agent_gateway.script.append(
        (
            "",
            [
                {
                    "name": "delegate",
                    "arguments": {"agent": "executor", "task": "做"},
                    "id": "d1",
                }
            ],
        )
    )
    agent_gateway.script.append(("执行结果", []))
    agent_gateway.script.append(("计划完成", []))

    response = await agent_client.post(
        "/api/agents/planning/chat/stream",
        json={"message": "请规划并执行"},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text

    events = parse_sse(response.text)
    deltas = [(data.get("agent"), data["text"]) for name, data in events if name == "delta"]
    assert "executor" in {agent for agent, _ in deltas}
    assert "".join(text for _, text in deltas if text) == "执行结果计划完成"

    done = next(data for name, data in events if name == "done")
    assert done["reply"] == "计划完成"
