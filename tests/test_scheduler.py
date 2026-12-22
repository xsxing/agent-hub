"""定时任务、cron 解析、调度 worker 与迁移测试。"""

from __future__ import annotations

import asyncio
import datetime as dt

import psycopg
import pytest
from agent_runtime import app as app_module
from agent_runtime.approvals.tokens import encrypt_token
from agent_runtime.cron import CronError, CronExpression, next_run_at, parse_cron
from agent_runtime.framework.config import ConfigError, Settings
from agent_runtime.models import AgentRun, ScheduledTask
from agent_runtime.scheduled_tasks import claim_due_tasks
from alembic import command
from alembic.config import Config
from asgi_lifespan import LifespanManager
from sqlalchemy import update

from tests.asgi_utils import async_client
from tests.conftest import AGENT_INI, alembic_upgrade, login, register
from tests.fakes import FakeGateway


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, tzinfo=dt.UTC)


# ---------------------------------------------------------------------------
# cron
# ---------------------------------------------------------------------------


def test_cron_basic_next_run_and_step():
    assert next_run_at("*/15 * * * *", utc(2026, 12, 21, 10, 7)) == utc(2026, 12, 21, 10, 15)
    assert next_run_at("*/15 * * * *", utc(2026, 12, 21, 10, 15)) == utc(2026, 12, 21, 10, 30)
    assert next_run_at("5-10/2 3 * * *", utc(2026, 12, 21, 3, 5)) == utc(2026, 12, 21, 3, 7)
    expr = parse_cron("0 9 * * *")
    assert expr.matches(utc(2026, 12, 21, 9, 0))
    assert not expr.matches(utc(2026, 12, 21, 9, 1))


def test_cron_month_and_year_boundaries():
    assert next_run_at("0 0 1 1 *", utc(2026, 12, 31, 23, 59)) == utc(2027, 1, 1)
    assert next_run_at("59 23 31 12 *", utc(2026, 12, 31, 23, 58)) == utc(2026, 12, 31, 23, 59)
    assert next_run_at("0 0 * * *", utc(2026, 12, 31, 23, 59)) == utc(2027, 1, 1)


def test_cron_leap_day_across_century():
    assert next_run_at("0 0 29 2 *", utc(2026, 3, 1)) == utc(2028, 2, 29)
    # 2100 年不是闰年；2096-03-01 之后下一次 2 月 29 日是 2104-02-29
    assert next_run_at("0 0 29 2 *", utc(2096, 3, 1)) == utc(2104, 2, 29)


def test_cron_names_and_day_of_week_semantics():
    assert next_run_at("0 9 * * mon-fri", utc(2026, 12, 18, 10, 0)) == utc(
        2026, 12, 21, 9, 0
    )  # 周五 10:00 后下一个工作日是周一 09:00
    assert next_run_at("0 0 * * sun", utc(2026, 12, 21, 0, 1)) == utc(2026, 12, 27)
    assert next_run_at("0 0 * * 7", utc(2026, 12, 21, 0, 1)) == utc(2026, 12, 27)
    # 日与周同时受限时为并集：13 号或周五
    expr = parse_cron("0 0 13 * fri")
    assert expr.matches(utc(2026, 12, 13, 0, 0))  # 周日但 13 号
    assert expr.matches(utc(2026, 12, 18, 0, 0))  # 周五
    assert not expr.matches(utc(2026, 12, 17, 0, 0))


def test_cron_invalid_expressions():
    for expression in (
        "",
        "* * * *",
        "* * * * * *",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * * 13 *",
        "* * * * 8",
        "*/0 * * * *",
        "5-1 * * * *",
        "abc * * * *",
        "1,,2 * * * *",
        "1-2-3 * * * *",
    ):
        with pytest.raises(CronError):
            parse_cron(expression)
    with pytest.raises(CronError):
        CronExpression.parse("0 0 31 2 *").next_after(utc(2026, 1, 1))


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def test_scheduler_settings_defaults_and_env(monkeypatch):
    for name in (
        "AGENT_SCHEDULER_ENABLED",
        "AGENT_SCHEDULER_POLL_SECONDS",
        "AGENT_BATCH_MAX_ITEMS",
        "AGENT_WEBHOOK_RATE_LIMIT_PER_MINUTE",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings.from_env()
    assert settings.scheduler_enabled is True
    assert settings.scheduler_poll_seconds == 30.0
    assert settings.batch_max_items == 20
    assert settings.webhook_rate_limit_per_minute == 60

    monkeypatch.setenv("AGENT_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("AGENT_SCHEDULER_POLL_SECONDS", "0.5")
    monkeypatch.setenv("AGENT_BATCH_MAX_ITEMS", "3")
    monkeypatch.setenv("AGENT_WEBHOOK_RATE_LIMIT_PER_MINUTE", "5")
    settings = Settings.from_env()
    assert settings.scheduler_enabled is False
    assert settings.scheduler_poll_seconds == 0.5
    assert settings.batch_max_items == 3
    assert settings.webhook_rate_limit_per_minute == 5

    monkeypatch.setenv("AGENT_SCHEDULER_ENABLED", "maybe")
    with pytest.raises(ConfigError, match="AGENT_SCHEDULER_ENABLED"):
        Settings.from_env()
    monkeypatch.setenv("AGENT_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("AGENT_SCHEDULER_POLL_SECONDS", "-1")
    with pytest.raises(ConfigError, match="AGENT_SCHEDULER_POLL_SECONDS"):
        Settings.from_env()


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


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
    await register(client, "scheduleruser")
    await register(client, "schedulerother")
    user = await login(client, "scheduleruser")
    other = await login(client, "schedulerother")
    return {
        "user": user["access_token"],
        "other": other["access_token"],
        "user_id": user["user"]["id"],
        "other_id": other["user"]["id"],
    }


async def _create_task(agent_client, token: str, **overrides):
    payload = {
        "agent": "chat",
        "name": "每日简报",
        "message": "总结一下今天的新闻",
        "cron_expression": "*/5 * * * *",
    }
    payload.update(overrides)
    return await agent_client.post("/api/scheduled-tasks", json=payload, headers=auth(token))


async def _make_due(agent_app, task_id: str, when: dt.datetime | None = None):
    urgent = when or (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1))
    async with agent_app.state.sessionmaker() as session:
        await session.execute(
            update(ScheduledTask).where(ScheduledTask.id == task_id).values(next_run_at=urgent)
        )
        await session.commit()


# ---------------------------------------------------------------------------
# CRUD / permissions
# ---------------------------------------------------------------------------


async def test_scheduled_task_crud_validation_and_permissions(agent_client, tokens):
    missing_auth = await agent_client.get("/api/scheduled-tasks")
    assert missing_auth.status_code == 401

    created = await _create_task(agent_client, tokens["user"])
    assert created.status_code == 201, created.text
    task = created.json()
    assert task["agent"] == "chat"
    assert task["name"] == "每日简报"
    assert task["message"] == task["prompt"] == "总结一下今天的新闻"
    assert task["enabled"] is True
    assert task["next_run_at"] is not None
    assert "encrypted_token" not in task
    next_at = dt.datetime.fromisoformat(task["next_run_at"])
    assert next_at.tzinfo is not None and next_at > dt.datetime.now(dt.UTC)

    listing = (await agent_client.get("/api/scheduled-tasks", headers=auth(tokens["user"]))).json()
    assert [item["id"] for item in listing] == [task["id"]]
    assert (
        await agent_client.get("/api/scheduled-tasks", headers=auth(tokens["other"]))
    ).json() == []

    detail = await agent_client.get(
        f"/api/scheduled-tasks/{task['id']}", headers=auth(tokens["user"])
    )
    assert detail.status_code == 200 and detail.json()["id"] == task["id"]

    for method, suffix, body in (
        ("get", f"/api/scheduled-tasks/{task['id']}", None),
        ("patch", f"/api/scheduled-tasks/{task['id']}", {"name": "x"}),
        ("delete", f"/api/scheduled-tasks/{task['id']}", None),
        ("get", f"/api/scheduled-tasks/{task['id']}/runs", None),
    ):
        kwargs = {"headers": auth(tokens["other"])}
        if body is not None:
            kwargs["json"] = body
        response = await getattr(agent_client, method)(suffix, **kwargs)
        assert response.status_code == 404

    # 禁用后 next_run_at 清空，重新启用重新计算；改 cron 重新计算
    disabled = await agent_client.patch(
        f"/api/scheduled-tasks/{task['id']}",
        json={"enabled": False},
        headers=auth(tokens["user"]),
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["enabled"] is False
    assert disabled.json()["next_run_at"] is None

    enabled = await agent_client.patch(
        f"/api/scheduled-tasks/{task['id']}",
        json={"enabled": True, "cron_expression": "0 8 * * *", "prompt": "新的提示"},
        headers=auth(tokens["user"]),
    )
    assert enabled.status_code == 200, enabled.text
    body = enabled.json()
    assert body["enabled"] is True
    assert body["cron_expression"] == "0 8 * * *"
    assert body["message"] == "新的提示"
    assert body["next_run_at"] is not None

    # 校验错误统一 400
    for payload, code in (
        ({"agent": "chat", "name": "x", "message": "hi", "cron_expression": "bad"}, "invalid_cron"),
        (
            {"agent": "chat", "name": "x", "message": "hi", "cron_expression": "0 0 31 2 *"},
            "invalid_cron",
        ),
        (
            {"agent": "nope", "name": "x", "message": "hi", "cron_expression": "* * * * *"},
            "invalid_agent",
        ),
        (
            {"agent": "chat", "name": "", "message": "hi", "cron_expression": "* * * * *"},
            "invalid_request",
        ),
        (
            {"agent": "chat", "name": "x", "message": "  ", "cron_expression": "* * * * *"},
            "invalid_request",
        ),
        (
            {
                "agent": "chat",
                "name": "x",
                "message": "hi",
                "cron_expression": "* * * * *",
                "enabled": "yes",
            },
            "invalid_request",
        ),
    ):
        response = await agent_client.post(
            "/api/scheduled-tasks", json=payload, headers=auth(tokens["user"])
        )
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["code"] == code

    bad_patch = await agent_client.patch(
        f"/api/scheduled-tasks/{task['id']}",
        json={"cron_expression": "61 * * * *"},
        headers=auth(tokens["user"]),
    )
    assert bad_patch.status_code == 400 and bad_patch.json()["detail"]["code"] == "invalid_cron"

    deleted = await agent_client.delete(
        f"/api/scheduled-tasks/{task['id']}", headers=auth(tokens["user"])
    )
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True
    gone = await agent_client.get(
        f"/api/scheduled-tasks/{task['id']}", headers=auth(tokens["user"])
    )
    assert gone.status_code == 404


async def test_scheduled_task_workspace_ownership(agent_client, tokens):
    created_ws = await agent_client.post(
        "/api/workspaces", json={"name": "任务工作区"}, headers=auth(tokens["other"])
    )
    assert created_ws.status_code in (200, 201), created_ws.text
    other_ws = created_ws.json()["id"]
    response = await _create_task(agent_client, tokens["user"], workspace_id=other_ws)
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "workspace_not_found"


# ---------------------------------------------------------------------------
# Worker 执行
# ---------------------------------------------------------------------------


async def test_worker_claims_due_task_once_and_records_success(
    agent_client, agent_app, agent_gateway, tokens
):
    task = (await _create_task(agent_client, tokens["user"])).json()
    now = dt.datetime.now(dt.UTC)
    await _make_due(agent_app, task["id"], now - dt.timedelta(seconds=30))
    agent_gateway.add("今天的简报：一切正常。")

    counts = await agent_app.state.scheduler.run_once(now=now)
    assert counts["tasks"] == 1
    assert len(agent_gateway.seen) == 1
    assert "总结一下今天的新闻" in str(agent_gateway.seen[0]["messages"][-1]["content"])

    updated = (
        await agent_client.get(f"/api/scheduled-tasks/{task['id']}", headers=auth(tokens["user"]))
    ).json()
    assert updated["last_status"] == "completed"
    assert updated["last_error"] is None
    assert updated["last_run_at"] is not None
    assert dt.datetime.fromisoformat(updated["next_run_at"]) > now

    runs = (
        await agent_client.get(
            f"/api/scheduled-tasks/{task['id']}/runs", headers=auth(tokens["user"])
        )
    ).json()
    assert len(runs) == 1
    run = runs[0]
    assert run["status"] == "completed"
    assert run["result"] == "今天的简报：一切正常。"
    assert run["error"] is None
    assert run["run_id"] is not None
    assert run["started_at"] is not None and run["finished_at"] is not None

    async with agent_app.state.sessionmaker() as session:
        agent_run = await session.get(AgentRun, run["run_id"])
        assert agent_run is not None and agent_run.status == "completed"
        assert agent_run.session_id is not None

    # 同一时间点再跑一轮不会重复触发
    again = await agent_app.state.scheduler.run_once(now=now)
    assert again["tasks"] == 0
    runs_after = (
        await agent_client.get(
            f"/api/scheduled-tasks/{task['id']}/runs", headers=auth(tokens["user"])
        )
    ).json()
    assert len(runs_after) == 1


async def test_worker_skips_disabled_task_and_advances_due_only(
    agent_client, agent_app, agent_gateway, tokens
):
    task = (await _create_task(agent_client, tokens["user"], enabled=False)).json()
    await _make_due(agent_app, task["id"])
    counts = await agent_app.state.scheduler.run_once()
    assert counts["tasks"] == 0
    assert agent_gateway.seen == []


async def test_concurrent_claim_returns_due_task_once(agent_app, agent_client, tokens):
    task = (await _create_task(agent_client, tokens["user"])).json()
    now = dt.datetime.now(dt.UTC)
    await _make_due(agent_app, task["id"], now - dt.timedelta(seconds=30))

    async def claim() -> list[dict]:
        async with agent_app.state.sessionmaker() as session:
            return await claim_due_tasks(session, now)

    first, second = await asyncio.gather(claim(), claim())
    assert len(first) + len(second) == 1
    claimed = (first + second)[0]
    assert claimed["task_id"] == task["id"]


async def test_expired_token_records_token_expired(agent_client, agent_app, tokens):
    task = (await _create_task(agent_client, tokens["user"])).json()
    now = dt.datetime.now(dt.UTC)
    await _make_due(agent_app, task["id"], now - dt.timedelta(seconds=30))
    async with agent_app.state.sessionmaker() as session:
        await session.execute(
            update(ScheduledTask)
            .where(ScheduledTask.id == task["id"])
            .values(
                encrypted_token=encrypt_token("expired-token"),
                encrypted_refresh_token=None,
            )
        )
        await session.commit()

    counts = await agent_app.state.scheduler.run_once(now=now)
    assert counts["tasks"] == 1

    runs = (
        await agent_client.get(
            f"/api/scheduled-tasks/{task['id']}/runs", headers=auth(tokens["user"])
        )
    ).json()
    assert runs[0]["status"] == "error"
    assert runs[0]["error"] == "token_expired"
    updated = (
        await agent_client.get(f"/api/scheduled-tasks/{task['id']}", headers=auth(tokens["user"]))
    ).json()
    assert updated["last_status"] == "error"
    assert updated["last_error"] == "token_expired"


async def test_corrupt_encrypted_token_records_token_expired(agent_client, agent_app, tokens):
    task = (await _create_task(agent_client, tokens["user"])).json()
    now = dt.datetime.now(dt.UTC)
    await _make_due(agent_app, task["id"], now - dt.timedelta(seconds=30))
    async with agent_app.state.sessionmaker() as session:
        await session.execute(
            update(ScheduledTask)
            .where(ScheduledTask.id == task["id"])
            .values(
                encrypted_token="not-a-valid-fernet-token",
                encrypted_refresh_token=None,
            )
        )
        await session.commit()
    await agent_app.state.scheduler.run_once(now=now)
    runs = (
        await agent_client.get(
            f"/api/scheduled-tasks/{task['id']}/runs", headers=auth(tokens["user"])
        )
    ).json()
    assert runs[0]["status"] == "error"
    assert runs[0]["error"] == "token_expired"


async def test_scheduler_disabled_by_default_and_env_can_enable(
    agent_client, agent_app, agent_gateway, tokens, monkeypatch, live_server, agent_database_url
):
    assert agent_app.state.scheduler.is_running is False

    # 独立 app 显式打开调度开关并缩短轮询，验证 lifespan 启动/停止
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    monkeypatch.setenv("AGENT_SCHEDULER_ENABLED", "true")
    monkeypatch.setenv("AGENT_SCHEDULER_POLL_SECONDS", "0.05")
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("AGENT_APPROVAL_TOKEN_KEY", "test-approval-key-0123456789abcdef")
    app2 = app_module.create_app(
        llm_gateway=agent_gateway,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )
    agent_gateway.add("后台轮询回复")
    async with LifespanManager(app2):
        async with async_client(app2) as client2:
            assert app2.state.scheduler.is_running is True
            task = (await _create_task(client2, tokens["user"])).json()
            async with app2.state.sessionmaker() as session:
                await session.execute(
                    update(ScheduledTask)
                    .where(ScheduledTask.id == task["id"])
                    .values(next_run_at=dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1))
                )
                await session.commit()
            status = None
            for _ in range(80):
                detail = (
                    await client2.get(
                        f"/api/scheduled-tasks/{task['id']}", headers=auth(tokens["user"])
                    )
                ).json()
                status = detail["last_status"]
                if status == "completed":
                    break
                await asyncio.sleep(0.05)
            assert status == "completed"
    assert app2.state.scheduler.is_running is False


# ---------------------------------------------------------------------------
# 迁移往返
# ---------------------------------------------------------------------------


def _sync_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def test_async_automation_migration_roundtrip(empty_database_url):
    previous = "d9e0f1a2b3c4"
    alembic_upgrade(empty_database_url, AGENT_INI, previous)
    with psycopg.connect(_sync_url(empty_database_url), autocommit=True) as conn:
        existing = {
            row[0]
            for row in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            ).fetchall()
        }
        assert "scheduled_tasks" not in existing

    alembic_upgrade(empty_database_url, AGENT_INI, "head")
    with psycopg.connect(_sync_url(empty_database_url), autocommit=True) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            ).fetchall()
        }
        for table in (
            "scheduled_tasks",
            "scheduled_task_runs",
            "webhooks",
            "webhook_deliveries",
            "batch_jobs",
            "batch_items",
        ):
            assert table in tables
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
            ).fetchall()
        }
        assert "ix_scheduled_tasks_enabled_next_run" in indexes
        assert "ix_webhook_deliveries_status_created" in indexes
        assert "ix_batch_items_status_created" in indexes
        columns = {
            row[0]
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'scheduled_tasks'"
            ).fetchall()
        }
        assert {"cron_expression", "encrypted_token", "next_run_at", "last_status"} <= columns

    cfg = Config(AGENT_INI)
    cfg.attributes["url"] = empty_database_url
    command.downgrade(cfg, previous)
    with psycopg.connect(_sync_url(empty_database_url), autocommit=True) as conn:
        remaining = {
            row[0]
            for row in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            ).fetchall()
        }
        assert "scheduled_tasks" not in remaining
        assert "batch_items" not in remaining
