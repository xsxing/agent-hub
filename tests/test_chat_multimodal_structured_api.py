"""聊天 API：图片附件端到端与结构化输出校验/持久化。"""

from __future__ import annotations

import json

import pytest
from agent_runtime.framework.structured_output import STRUCTURED_OUTPUT_INVALID_TEXT

from tests.conftest import bearer, login, register
from tests.fakes import FakeGateway

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string"}},
    "required": ["name"],
    "additionalProperties": False,
}


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setenv("AGENT_APPROVAL_TOKEN_KEY", "test-approval-key-0123456789abcdef")
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", str(tmp_path / "wsroot"))
    from agent_runtime.app import create_app

    return create_app(
        llm_gateway=agent_gateway,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )


@pytest.fixture
async def token(client):
    await register(client, "mmuser")
    return await login(client, "mmuser")


@pytest.fixture
async def token_b(client):
    await register(client, "mmother")
    return await login(client, "mmother")


async def _upload(agent_client, auth, name="a.png", data=PNG):
    response = await agent_client.post(
        "/api/assets", headers=auth, files={"file": (name, data, "image/png")}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _chat(agent_client, auth, body):
    return await agent_client.post("/api/agents/chat/chat", json=body, headers=auth)


def parse_sse(body: str):
    frames = []
    for block in body.split("\n\n"):
        block = block.strip()
        if not block or block.startswith(":"):
            continue
        event = "message"
        data = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data.append(line[len("data:") :].lstrip())
        if data:
            frames.append((event, json.loads("\n".join(data))))
    return frames


async def test_chat_with_image_attachment_resolves_to_multimodal_content(
    agent_client, agent_gateway, token
):
    auth = bearer(token)
    asset = await _upload(agent_client, auth)
    agent_gateway.script.append(("我看到一张图片", []))

    response = await _chat(
        agent_client,
        auth,
        {
            "message": "图里是什么？",
            "image_attachments": [{"asset_id": asset["id"], "detail": "high"}],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] == "我看到一张图片"
    assert body["stop_reason"] == "completed"

    seen_messages = agent_gateway.seen[0]["messages"]
    user_message = seen_messages[-1]
    assert user_message["role"] == "user"
    parts = user_message["content"]
    assert isinstance(parts, list)
    assert parts[0] == {"type": "text", "text": "图里是什么？"}
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["detail"] == "high"
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")

    history = await agent_client.get(
        f"/api/agents/chat/chat/{body['session_id']}/messages", headers=auth
    )
    assert history.status_code == 200, history.text
    rows = history.json()
    assert rows[0]["role"] == "user"
    assert rows[0]["image_attachments"] == [
        {
            "asset_id": asset["id"],
            "mime": "image/png",
            "size": len(PNG),
            "detail": "high",
        }
    ]
    # 历史不返回 base64 或本地路径。
    assert "base64" not in json.dumps(rows[0])
    assert rows[1]["structured_output"] is None


async def test_chat_with_signed_asset_token(agent_client, agent_gateway, token):
    auth = bearer(token)
    asset = await _upload(agent_client, auth)
    signed = await agent_client.post(
        "/api/assets/sign", headers=auth, json={"refs": [f"asset://{asset['id']}"]}
    )
    url = signed.json()["items"][0]["url"]
    token_value = url.rsplit("/", 1)[-1]
    agent_gateway.script.append(("ok", []))

    response = await _chat(
        agent_client,
        auth,
        {"message": "看图", "image_attachments": [{"asset_token": token_value}]},
    )
    assert response.status_code == 200, response.text
    parts = agent_gateway.seen[0]["messages"][-1]["content"]
    assert parts[1]["image_url"]["detail"] == "auto"


async def test_image_attachment_validation_errors(agent_client, token, token_b):
    auth = bearer(token)
    other = bearer(token_b)

    # 他人的资产不可用
    other_asset = await _upload(agent_client, other)
    response = await _chat(
        agent_client,
        auth,
        {"message": "看图", "image_attachments": [{"asset_id": other_asset["id"]}]},
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "asset_not_found"

    # 两者都缺 / 同时提供
    for item in ({"detail": "auto"}, {"asset_id": "a", "asset_token": "b"}):
        response = await _chat(agent_client, auth, {"message": "看图", "image_attachments": [item]})
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "invalid_image_attachment"

    # 无效 token
    response = await _chat(
        agent_client,
        auth,
        {"message": "看图", "image_attachments": [{"asset_token": "bad.token"}]},
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_asset_token"

    # 数量超限（默认 4）
    asset = await _upload(agent_client, auth)
    response = await _chat(
        agent_client,
        auth,
        {
            "message": "看图",
            "image_attachments": [{"asset_id": asset["id"]} for _ in range(5)],
        },
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "too_many_images"


async def test_multimodal_history_replayed_to_model_and_stream_works(
    agent_client, agent_gateway, token
):
    auth = bearer(token)
    asset = await _upload(agent_client, auth)
    agent_gateway.script.append(("第一轮", []))
    first = await _chat(
        agent_client,
        auth,
        {"message": "第一轮看图", "image_attachments": [{"asset_id": asset["id"]}]},
    )
    assert first.status_code == 200, first.text
    sid = first.json()["session_id"]

    # 第二轮不带新图片：历史中已持久化的图片仍会作为多模态内容送回模型。
    agent_gateway.script.append(("第二轮", []))
    second = await _chat(agent_client, auth, {"message": "继续", "session_id": sid})
    assert second.status_code == 200, second.text
    second_messages = agent_gateway.seen[-1]["messages"]
    historical_user = next(
        message
        for message in second_messages
        if message["role"] == "user" and isinstance(message["content"], list)
    )
    assert historical_user["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert second_messages[-1] == {"role": "user", "content": "继续"}

    # 流式端点同样支持图片附件。
    agent_gateway.script.append(("流式回复", []))
    response = await agent_client.post(
        "/api/agents/chat/chat/stream",
        json={
            "message": "流式看图",
            "image_attachments": [{"asset_id": asset["id"]}],
        },
        headers=auth,
    )
    assert response.status_code == 200, response.text
    frames = parse_sse(response.text)
    done = next(data for event, data in frames if event == "done")
    assert done["reply"] == "流式回复"
    parts = agent_gateway.stream_seen[-1]["messages"][-1]["content"]
    assert isinstance(parts, list) and parts[1]["type"] == "image_url"


async def test_structured_output_success_retry_and_persistence(agent_client, agent_gateway, token):
    auth = bearer(token)
    agent_gateway.script.append(("不是 JSON", []))
    agent_gateway.script.append((json.dumps({"name": "Alice"}), []))
    response = await _chat(
        agent_client,
        auth,
        {"message": "输出 JSON", "response_schema": SCHEMA, "structured_retries": 1},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stop_reason"] == "completed"
    assert body["structured_output"] == {"name": "Alice"}
    assert "structured_output_error" not in body
    # response_format 已传给网关配置。
    fmt = agent_gateway.seen[0]["config"].response_format
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["schema"] == SCHEMA
    assert len(agent_gateway.seen) == 2

    history = await agent_client.get(
        f"/api/agents/chat/chat/{body['session_id']}/messages", headers=auth
    )
    rows = history.json()
    assert rows[0]["role"] == "user" and rows[0]["structured_output"] is None
    assert rows[1]["role"] == "assistant"
    assert rows[1]["structured_output"] == {"name": "Alice"}


async def test_structured_output_invalid_after_retries(agent_client, agent_gateway, token):
    auth = bearer(token)
    agent_gateway.script.append(("bad json", []))
    agent_gateway.script.append((json.dumps({"name": 123}), []))
    response = await _chat(
        agent_client,
        auth,
        {"message": "输出 JSON", "response_schema": SCHEMA, "structured_retries": 1},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stop_reason"] == "structured_output_invalid"
    assert body["reply"] == STRUCTURED_OUTPUT_INVALID_TEXT
    assert body["structured_output_error"]
    assert "$.name" in body["structured_output_error"]
    assert "structured_output" not in body

    sid = body["session_id"]
    history = await agent_client.get(f"/api/agents/chat/chat/{sid}/messages", headers=auth)
    rows = history.json()
    assistant = rows[-1]
    assert assistant["role"] == "assistant"
    assert assistant["structured_output"] is None
    assert assistant["content"] == STRUCTURED_OUTPUT_INVALID_TEXT

    events = await agent_client.get(f"/api/agents/chat/chat/{sid}/events", headers=auth)
    finish = next(event for event in events.json() if event["kind"] == "finish")
    assert finish["stop_reason"] == "structured_output_invalid"


async def test_structured_output_schema_validation_errors(agent_client, token):
    auth = bearer(token)
    response = await _chat(
        agent_client, auth, {"message": "hi", "response_schema": {"type": "nope"}}
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_response_schema"

    response = await _chat(
        agent_client,
        auth,
        {"message": "hi", "response_schema": {"type": "object", "description": "x" * 9000}},
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_response_schema"

    response = await _chat(
        agent_client,
        auth,
        {"message": "hi", "response_schema": SCHEMA, "structured_retries": 99},
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_request"


async def test_structured_output_stream_done_payload(agent_client, agent_gateway, token):
    auth = bearer(token)
    agent_gateway.script.append((json.dumps({"name": "流式"}), []))
    response = await agent_client.post(
        "/api/agents/chat/chat/stream",
        json={"message": "输出 JSON", "response_schema": SCHEMA},
        headers=auth,
    )
    assert response.status_code == 200, response.text
    frames = parse_sse(response.text)
    done = next(data for event, data in frames if event == "done")
    assert done["stop_reason"] == "completed"
    assert done["structured_output"] == {"name": "流式"}
