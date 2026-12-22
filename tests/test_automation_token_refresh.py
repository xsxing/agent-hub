"""后台自动化凭证自动刷新：独立 refresh token 签发、保存、调度时刷新写回。"""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest
from agent_runtime import app as app_module
from agent_runtime.approvals.tokens import decrypt_token, encrypt_token
from agent_runtime.models import BatchJob, ScheduledTask, Webhook
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from asgi_lifespan import LifespanManager
from sqlalchemy import inspect, update
from sqlalchemy.ext.asyncio import create_async_engine

from tests.asgi_utils import alembic_upgrade_async, async_client
from tests.conftest import AGENT_INI, bearer, login, register
from tests.fakes import FakeGateway


async def test_background_token_endpoint_issues_independent_refresh_token(client):
    await register(client, "bgtokenuser")
    tokens = await login(client, "bgtokenuser")

    response = await client.post("/api/auth/background-token", headers=bearer(tokens))
    assert response.status_code == 201, response.text
    data = response.json()
    assert isinstance(data["refresh_token"], str) and len(data["refresh_token"]) > 20
    assert data["expires_in"] == 14 * 24 * 3600

    refreshed = await client.post(
        "/api/auth/refresh", json={"refresh_token": data["refresh_token"]}
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["access_token"]
    assert refreshed.json()["refresh_token"] != data["refresh_token"]

    # 后台 refresh token 是独立签发，不消费登录时的 refresh token
    original = await client.post(
        "/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert original.status_code == 200, original.text


async def test_background_token_requires_authentication(client):
    response = await client.post("/api/auth/background-token")
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Agent Runtime：创建时保存独立 refresh token，调度执行时自动刷新
# ---------------------------------------------------------------------------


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
async def agent_client(agent_app):
    async with LifespanManager(agent_app):
        async with async_client(agent_app) as client:
            yield client


@pytest.fixture
async def tokens(client):
    await register(client, "tokrefreshuser")
    await register(client, "tokrefreshother")
    user = await login(client, "tokrefreshuser")
    other = await login(client, "tokrefreshother")
    return {
        "user": user["access_token"],
        "user_refresh": user["refresh_token"],
        "other": other["access_token"],
        "user_id": user["user"]["id"],
    }


async def _create_task(agent_client, token: str) -> dict:
    response = await agent_client.post(
        "/api/scheduled-tasks",
        json={
            "agent": "chat",
            "name": "自动刷新测试",
            "message": "你好",
            "cron_expression": "*/5 * * * *",
        },
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _make_task_due(agent_app, task_id: str) -> None:
    async with agent_app.state.sessionmaker() as session:
        await session.execute(
            update(ScheduledTask)
            .where(ScheduledTask.id == task_id)
            .values(next_run_at=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1))
        )
        await session.commit()


async def test_created_task_stores_independent_refresh_token(
    agent_client, agent_app, tokens, client
):
    first = await _create_task(agent_client, tokens["user"])
    second = await _create_task(agent_client, tokens["user"])
    async with agent_app.state.sessionmaker() as session:
        first_row = await session.get(ScheduledTask, first["id"])
        second_row = await session.get(ScheduledTask, second["id"])
        assert first_row is not None and second_row is not None
        assert first_row.encrypted_refresh_token
        assert second_row.encrypted_refresh_token
        assert first_row.encrypted_refresh_token != second_row.encrypted_refresh_token
        first_refresh = decrypt_token(first_row.encrypted_refresh_token)
        second_refresh = decrypt_token(second_row.encrypted_refresh_token)
    assert first_refresh and second_refresh and first_refresh != second_refresh

    # 两个资源各有独立 refresh token：刷新第一个不影响第二个
    refreshed_first = await client.post("/api/auth/refresh", json={"refresh_token": first_refresh})
    assert refreshed_first.status_code == 200, refreshed_first.text
    refreshed_second = await client.post(
        "/api/auth/refresh", json={"refresh_token": second_refresh}
    )
    assert refreshed_second.status_code == 200, refreshed_second.text
    # 原登录 refresh token 也仍然有效
    original = await client.post(
        "/api/auth/refresh", json={"refresh_token": tokens["user_refresh"]}
    )
    assert original.status_code == 200, original.text


async def test_scheduler_refreshes_expired_access_token_and_persists(
    agent_client, agent_app, agent_gateway, tokens, client
):
    task = await _create_task(agent_client, tokens["user"])
    async with agent_app.state.sessionmaker() as session:
        row = await session.get(ScheduledTask, task["id"])
        assert row is not None
        old_refresh_cipher = row.encrypted_refresh_token
        row.encrypted_token = encrypt_token("expired-access-token")
        await session.commit()
    await _make_task_due(agent_app, task["id"])
    agent_gateway.add("自动刷新后执行成功")

    counts = await agent_app.state.scheduler.run_once()
    assert counts["tasks"] == 1
    runs = (
        await agent_client.get(
            f"/api/scheduled-tasks/{task['id']}/runs", headers=auth(tokens["user"])
        )
    ).json()
    assert runs[0]["status"] == "completed", runs[0]
    assert runs[0]["result"] == "自动刷新后执行成功"

    async with agent_app.state.sessionmaker() as session:
        row = await session.get(ScheduledTask, task["id"])
        assert row is not None
        assert row.encrypted_refresh_token not in (None, old_refresh_cipher)
        new_access = decrypt_token(row.encrypted_token)
        new_refresh = decrypt_token(row.encrypted_refresh_token)
    assert new_access and new_access != "expired-access-token"
    assert new_refresh
    # 写回的新 refresh token 仍然可用
    checked = await client.post("/api/auth/refresh", json={"refresh_token": new_refresh})
    assert checked.status_code == 200, checked.text


async def test_scheduler_reports_token_expired_when_refresh_invalid(
    agent_client, agent_app, tokens
):
    task = await _create_task(agent_client, tokens["user"])
    async with agent_app.state.sessionmaker() as session:
        await session.execute(
            update(ScheduledTask)
            .where(ScheduledTask.id == task["id"])
            .values(
                encrypted_token=encrypt_token("expired-access-token"),
                encrypted_refresh_token=encrypt_token("invalid-refresh-token"),
            )
        )
        await session.commit()
    await _make_task_due(agent_app, task["id"])
    await agent_app.state.scheduler.run_once()
    runs = (
        await agent_client.get(
            f"/api/scheduled-tasks/{task['id']}/runs", headers=auth(tokens["user"])
        )
    ).json()
    assert runs[0]["status"] == "error"
    assert runs[0]["error"] == "token_expired"


async def test_scheduler_old_resource_without_refresh_token_still_token_expired(
    agent_client, agent_app, tokens
):
    task = await _create_task(agent_client, tokens["user"])
    async with agent_app.state.sessionmaker() as session:
        await session.execute(
            update(ScheduledTask)
            .where(ScheduledTask.id == task["id"])
            .values(
                encrypted_token=encrypt_token("expired-access-token"),
                encrypted_refresh_token=None,
            )
        )
        await session.commit()
    await _make_task_due(agent_app, task["id"])
    await agent_app.state.scheduler.run_once()
    runs = (
        await agent_client.get(
            f"/api/scheduled-tasks/{task['id']}/runs", headers=auth(tokens["user"])
        )
    ).json()
    assert runs[0]["status"] == "error"
    assert runs[0]["error"] == "token_expired"


async def test_webhook_auto_refreshes_expired_access_token(
    agent_client, agent_app, agent_gateway, tokens
):
    created = (
        await agent_client.post(
            "/api/webhooks",
            json={"agent": "chat", "name": "刷新钩子"},
            headers=auth(tokens["user"]),
        )
    ).json()
    async with agent_app.state.sessionmaker() as session:
        row = await session.get(Webhook, created["id"])
        assert row is not None
        assert row.encrypted_refresh_token
        old_refresh_cipher = row.encrypted_refresh_token
        row.encrypted_token = encrypt_token("expired-webhook-access")
        await session.commit()

    triggered = await agent_client.post(
        f"/api/webhooks/{created['id']}",
        json={"message": "触发一下"},
        headers={"X-Webhook-Secret": created["secret"]},
    )
    assert triggered.status_code == 202, triggered.text
    agent_gateway.add("Webhook 自动刷新成功")
    counts = await agent_app.state.scheduler.run_once()
    assert counts["deliveries"] == 1
    deliveries = (
        await agent_client.get(
            f"/api/webhooks/{created['id']}/deliveries", headers=auth(tokens["user"])
        )
    ).json()
    assert deliveries[0]["status"] == "completed", deliveries[0]
    async with agent_app.state.sessionmaker() as session:
        row = await session.get(Webhook, created["id"])
        assert row is not None
        assert row.encrypted_refresh_token not in (None, old_refresh_cipher)
        assert decrypt_token(row.encrypted_token) not in (None, "expired-webhook-access")


async def test_batch_auto_refreshes_expired_access_token(
    agent_client, agent_app, agent_gateway, tokens
):
    created = await agent_client.post(
        "/api/batches",
        json={"items": [{"agent": "chat", "message": "批量测试"}]},
        headers=auth(tokens["user"]),
    )
    assert created.status_code == 202, created.text
    batch_id = created.json()["id"]
    async with agent_app.state.sessionmaker() as session:
        row = await session.get(BatchJob, batch_id)
        assert row is not None
        assert row.encrypted_refresh_token
        old_refresh_cipher = row.encrypted_refresh_token
        row.encrypted_token = encrypt_token("expired-batch-access")
        await session.commit()

    agent_gateway.add("批量自动刷新成功")
    counts = await agent_app.state.scheduler.run_once()
    assert counts["batch_items"] == 1
    detail = (
        await agent_client.get(f"/api/batches/{batch_id}", headers=auth(tokens["user"]))
    ).json()
    assert detail["items"][0]["status"] == "completed", detail
    async with agent_app.state.sessionmaker() as session:
        row = await session.get(BatchJob, batch_id)
        assert row is not None
        assert row.encrypted_refresh_token not in (None, old_refresh_cipher)
        assert decrypt_token(row.encrypted_token) not in (None, "expired-batch-access")


async def test_refresh_token_migration_roundtrip(empty_database_url):
    await alembic_upgrade_async(empty_database_url, AGENT_INI, "a4b5c6d7e8f9")
    cfg = AlembicConfig(AGENT_INI)
    cfg.attributes["url"] = empty_database_url
    await asyncio.to_thread(alembic_command.upgrade, cfg, "head")
    engine = create_async_engine(empty_database_url)
    try:
        async with engine.connect() as conn:
            for table in ("scheduled_tasks", "webhooks", "batch_jobs"):
                columns = await conn.run_sync(
                    lambda c, t=table: {col["name"] for col in inspect(c).get_columns(t)}
                )
                assert "encrypted_refresh_token" in columns
    finally:
        await engine.dispose()

    await asyncio.to_thread(alembic_command.downgrade, cfg, "a4b5c6d7e8f9")
    engine = create_async_engine(empty_database_url)
    try:
        async with engine.connect() as conn:
            for table in ("scheduled_tasks", "webhooks", "batch_jobs"):
                columns = await conn.run_sync(
                    lambda c, t=table: {col["name"] for col in inspect(c).get_columns(t)}
                )
                assert "encrypted_refresh_token" not in columns
    finally:
        await engine.dispose()
