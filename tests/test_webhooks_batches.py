"""Webhook 与批量运行 API / 后台执行测试。"""

from __future__ import annotations

from dataclasses import replace

import pytest
from agent_runtime import app as app_module
from agent_runtime.approvals.tokens import encrypt_token
from agent_runtime.models import BatchJob, Webhook
from sqlalchemy import update

from tests.conftest import login, register
from tests.fakes import FakeGateway


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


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
    return app_module.create_app(
        llm_gateway=agent_gateway,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )


@pytest.fixture
async def tokens(client):
    await register(client, "automationuser")
    await register(client, "automationother")
    user = await login(client, "automationuser")
    other = await login(client, "automationother")
    return {
        "user": user["access_token"],
        "other": other["access_token"],
        "user_id": user["user"]["id"],
        "other_id": other["user"]["id"],
    }


async def _create_webhook(agent_client, token: str, **overrides):
    payload = {"agent": "chat", "name": "外部事件"}
    payload.update(overrides)
    return await agent_client.post("/api/webhooks", json=payload, headers=auth(token))


def _trigger_headers(secret: str | None) -> dict[str, str]:
    return {} if secret is None else {"X-Webhook-Secret": secret}


# ---------------------------------------------------------------------------
# Webhook 管理与触发
# ---------------------------------------------------------------------------


async def test_webhook_crud_secret_once_and_permissions(agent_client, tokens):
    assert (await agent_client.get("/api/webhooks")).status_code == 401

    response = await _create_webhook(agent_client, tokens["user"])
    assert response.status_code == 201, response.text
    created = response.json()
    secret = created["secret"]
    assert secret.startswith("whsec_")
    assert created["secret_prefix"] == secret[:12]
    assert "secret_hash" not in created
    assert created["enabled"] is True
    assert created["revoked_at"] is None

    listing = (await agent_client.get("/api/webhooks", headers=auth(tokens["user"]))).json()
    assert len(listing) == 1
    assert "secret" not in listing[0]
    assert "secret_hash" not in listing[0]
    assert listing[0]["secret_prefix"] == secret[:12]

    detail = await agent_client.get(f"/api/webhooks/{created['id']}", headers=auth(tokens["user"]))
    assert detail.status_code == 200
    assert "secret" not in detail.json()

    assert (await agent_client.get("/api/webhooks", headers=auth(tokens["other"]))).json() == []
    for method, path in (
        ("get", f"/api/webhooks/{created['id']}"),
        ("delete", f"/api/webhooks/{created['id']}"),
        ("get", f"/api/webhooks/{created['id']}/deliveries"),
    ):
        other_resp = await getattr(agent_client, method)(path, headers=auth(tokens["other"]))
        assert other_resp.status_code == 404

    revoked = await agent_client.delete(
        f"/api/webhooks/{created['id']}", headers=auth(tokens["user"])
    )
    assert revoked.status_code == 200
    assert revoked.json()["deleted"] is True
    assert revoked.json()["revoked_at"] is not None
    assert (await agent_client.get("/api/webhooks", headers=auth(tokens["user"]))).json() == []
    with_revoked = (
        await agent_client.get("/api/webhooks?include_revoked=true", headers=auth(tokens["user"]))
    ).json()
    assert len(with_revoked) == 1

    for payload, code in (
        ({"name": "x"}, "invalid_request"),
        ({"agent": "nope", "name": "x"}, "invalid_agent"),
        ({"agent": "chat", "name": ""}, "invalid_request"),
    ):
        bad = await agent_client.post("/api/webhooks", json=payload, headers=auth(tokens["user"]))
        assert bad.status_code == 400, bad.text
        assert bad.json()["detail"]["code"] == code


async def test_webhook_trigger_auth_validation_and_delivery_execution(
    agent_client, agent_app, agent_gateway, tokens
):
    created = (await _create_webhook(agent_client, tokens["user"])).json()
    webhook_id = created["id"]
    secret = created["secret"]
    url = f"/api/webhooks/{webhook_id}"
    body = {"message": "外部系统通知：订单已支付"}

    missing = await agent_client.post(url, json=body)
    assert missing.status_code == 401
    wrong = await agent_client.post(url, json=body, headers=_trigger_headers("whsec_wrong"))
    assert wrong.status_code == 401
    unknown = await agent_client.post(
        "/api/webhooks/not-exist", json=body, headers=_trigger_headers(secret)
    )
    assert unknown.status_code == 404

    empty_message = await agent_client.post(
        url, json={"message": "   "}, headers=_trigger_headers(secret)
    )
    assert empty_message.status_code == 400
    assert empty_message.json()["detail"]["code"] == "invalid_request"

    triggered = await agent_client.post(url, json=body, headers=_trigger_headers(secret))
    assert triggered.status_code == 202, triggered.text
    delivery = triggered.json()
    assert delivery["status"] == "queued"
    assert delivery["delivery_id"]

    queued = (
        await agent_client.get(
            f"/api/webhooks/{webhook_id}/deliveries", headers=auth(tokens["user"])
        )
    ).json()
    assert len(queued) == 1
    assert queued[0]["id"] == delivery["delivery_id"]
    assert queued[0]["status"] == "queued"
    assert queued[0]["run_id"] is None

    agent_gateway.add("已记录订单支付通知")
    counts = await agent_app.state.scheduler.run_once()
    assert counts["deliveries"] == 1
    assert len(agent_gateway.seen) == 1
    assert "外部系统通知" in str(agent_gateway.seen[0]["messages"][-1]["content"])

    finished = (
        await agent_client.get(
            f"/api/webhooks/{webhook_id}/deliveries", headers=auth(tokens["user"])
        )
    ).json()
    assert finished[0]["status"] == "completed"
    assert finished[0]["error"] is None
    assert finished[0]["run_id"] is not None
    assert finished[0]["finished_at"] is not None


async def test_webhook_revoked_and_rate_limited(agent_client, agent_app, tokens):
    created = (await _create_webhook(agent_client, tokens["user"])).json()
    webhook_id = created["id"]
    secret = created["secret"]
    url = f"/api/webhooks/{webhook_id}"

    await agent_client.delete(url, headers=auth(tokens["user"]))
    revoked_trigger = await agent_client.post(
        url, json={"message": "hi"}, headers=_trigger_headers(secret)
    )
    assert revoked_trigger.status_code == 404

    second = (await _create_webhook(agent_client, tokens["user"])).json()
    agent_app.config["AGENT_SETTINGS"] = replace(
        agent_app.config["AGENT_SETTINGS"], webhook_rate_limit_per_minute=1
    )
    second_url = f"/api/webhooks/{second['id']}"
    first = await agent_client.post(
        second_url, json={"message": "one"}, headers=_trigger_headers(second["secret"])
    )
    assert first.status_code == 202
    limited = await agent_client.post(
        second_url, json={"message": "two"}, headers=_trigger_headers(second["secret"])
    )
    assert limited.status_code == 429
    assert limited.json()["detail"]["code"] == "rate_limited"
    assert limited.headers.get("Retry-After") == "60"


async def test_webhook_expired_token_records_error(agent_client, agent_app, tokens):
    created = (await _create_webhook(agent_client, tokens["user"])).json()
    async with agent_app.state.sessionmaker() as session:
        await session.execute(
            update(Webhook)
            .where(Webhook.id == created["id"])
            .values(
                encrypted_token=encrypt_token("expired-webhook-token"),
                encrypted_refresh_token=None,
            )
        )
        await session.commit()
    triggered = await agent_client.post(
        f"/api/webhooks/{created['id']}",
        json={"message": "ping"},
        headers=_trigger_headers(created["secret"]),
    )
    assert triggered.status_code == 202
    await agent_app.state.scheduler.run_once()
    deliveries = (
        await agent_client.get(
            f"/api/webhooks/{created['id']}/deliveries", headers=auth(tokens["user"])
        )
    ).json()
    assert deliveries[0]["status"] == "error"
    assert deliveries[0]["error"] == "token_expired"
    assert deliveries[0]["run_id"] is None


# ---------------------------------------------------------------------------
# 批量运行
# ---------------------------------------------------------------------------


async def test_batch_validation_and_cap(agent_client, agent_app, tokens):
    assert (await agent_client.get("/api/batches")).status_code == 401

    async def post(body):
        return await agent_client.post("/api/batches", json=body, headers=auth(tokens["user"]))

    for body, code in (
        ({"items": []}, "invalid_batch"),
        ({"items": "not-list"}, "invalid_request"),
        ({"items": [{"agent": "nope", "message": "hi"}]}, "invalid_agent"),
        ({"items": [{"agent": "chat", "message": "  "}]}, "invalid_request"),
        ({"items": [{"agent": "chat", "message": "hi", "web_search": "yes"}]}, "invalid_request"),
    ):
        response = await post(body)
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["code"] == code

    too_many = [{"agent": "chat", "message": f"msg-{index}"} for index in range(21)]
    capped = await post({"items": too_many})
    assert capped.status_code == 400
    assert capped.json()["detail"]["code"] == "batch_too_many"

    agent_app.config["AGENT_SETTINGS"] = replace(
        agent_app.config["AGENT_SETTINGS"], batch_max_items=2
    )
    capped_small = await post(
        {
            "items": [
                {"agent": "chat", "message": "a"},
                {"agent": "chat", "message": "b"},
                {"agent": "chat", "message": "c"},
            ]
        }
    )
    assert capped_small.status_code == 400
    assert capped_small.json()["detail"]["code"] == "batch_too_many"

    bad_ws = await post(
        {"items": [{"agent": "chat", "message": "hi", "workspace_id": "missing-workspace"}]}
    )
    assert bad_ws.status_code == 404


async def test_batch_create_poll_and_worker_execution(
    agent_client, agent_app, agent_gateway, tokens
):
    payload = {
        "name": "夜间批处理",
        "items": [
            {"agent": "chat", "message": "第一条"},
            {"agent": "chat", "message": "第二条", "display_message": "第二条展示"},
        ],
    }
    response = await agent_client.post("/api/batches", json=payload, headers=auth(tokens["user"]))
    assert response.status_code == 202, response.text
    batch = response.json()
    assert batch["status"] == "queued"
    assert batch["name"] == "夜间批处理"
    assert batch["counts"]["total"] == 2
    assert [item["position"] for item in batch["items"]] == [0, 1]
    assert all(item["status"] == "queued" for item in batch["items"])

    batch_id = batch["id"]
    assert (await agent_client.get("/api/batches", headers=auth(tokens["other"]))).json() == []
    other_detail = await agent_client.get(f"/api/batches/{batch_id}", headers=auth(tokens["other"]))
    assert other_detail.status_code == 404

    agent_gateway.add("回复一").add("回复二")
    counts = await agent_app.state.scheduler.run_once()
    assert counts["batch_items"] == 2
    assert len(agent_gateway.seen) == 2

    finished = await agent_client.get(f"/api/batches/{batch_id}", headers=auth(tokens["user"]))
    assert finished.status_code == 200
    body = finished.json()
    assert body["status"] == "completed"
    assert body["finished_at"] is not None
    assert body["counts"] == {
        "total": 2,
        "queued": 0,
        "running": 0,
        "completed": 2,
        "error": 0,
        "cancelled": 0,
    }
    items = body["items"]
    assert [item["status"] for item in items] == ["completed", "completed"]
    assert [item["result"] for item in items] == ["回复一", "回复二"]
    assert all(item["run_id"] is not None for item in items)
    assert all(item["session_id"] is not None for item in items)
    assert items[0]["session_id"] != items[1]["session_id"]
    assert all(item["error"] is None for item in items)
    assert "第二条" in str(agent_gateway.seen[1]["messages"][-1]["content"])
    # display_message 只影响落库/展示，不进入模型输入
    second_messages = (
        await agent_client.get(
            f"/api/agents/chat/chat/{items[1]['session_id']}/messages",
            headers=auth(tokens["user"]),
        )
    ).json()
    assert [row["role"] for row in second_messages] == ["user", "assistant"]
    assert second_messages[0]["content"] == "第二条展示"
    assert second_messages[1]["content"] == "回复二"

    listing = (await agent_client.get("/api/batches", headers=auth(tokens["user"]))).json()
    assert [item["id"] for item in listing] == [batch_id]


async def test_batch_item_error_updates_batch_status(agent_client, agent_app, tokens):
    response = await agent_client.post(
        "/api/batches",
        json={"items": [{"agent": "chat", "message": "会失败"}]},
        headers=auth(tokens["user"]),
    )
    assert response.status_code == 202
    batch_id = response.json()["id"]
    async with agent_app.state.sessionmaker() as session:
        await session.execute(
            update(BatchJob)
            .where(BatchJob.id == batch_id)
            .values(
                encrypted_token=encrypt_token("expired-batch-token"),
                encrypted_refresh_token=None,
            )
        )
        await session.commit()

    await agent_app.state.scheduler.run_once()
    detail = (
        await agent_client.get(f"/api/batches/{batch_id}", headers=auth(tokens["user"]))
    ).json()
    assert detail["status"] == "error"
    assert detail["items"][0]["status"] == "error"
    assert detail["items"][0]["error"] == "token_expired"
    assert detail["items"][0]["result"] is None
    assert detail["finished_at"] is not None


async def test_batch_item_can_append_to_existing_session(
    agent_client, agent_app, agent_gateway, tokens
):
    agent_gateway.add("会话回复")
    first = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "建立会话"}, headers=auth(tokens["user"])
    )
    assert first.status_code == 200, first.text
    session_id = first.json()["session_id"]

    # 上一个请求已消费一条脚本；为 batch 再补一条
    agent_gateway.add("续写回复")
    response = await agent_client.post(
        "/api/batches",
        json={
            "items": [
                {
                    "agent": "chat",
                    "message": "续写这条会话",
                    "session_id": session_id,
                    "workspace_id": None,
                }
            ]
        },
        headers=auth(tokens["user"]),
    )
    assert response.status_code == 202, response.text
    await agent_app.state.scheduler.run_once()
    detail = (
        await agent_client.get(
            f"/api/batches/{response.json()['id']}", headers=auth(tokens["user"])
        )
    ).json()
    item = detail["items"][0]
    assert item["status"] == "completed"
    assert item["session_id"] == session_id
    messages = (
        await agent_client.get(
            f"/api/agents/chat/chat/{session_id}/messages", headers=auth(tokens["user"])
        )
    ).json()
    assert [row["role"] for row in messages][-2:] == ["user", "assistant"]
    assert messages[-1]["content"] == "续写回复"
