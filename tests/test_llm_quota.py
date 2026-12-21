"""用量账本、配额、价格与运行时 QuotaGuard 测试。"""

import asyncio
import datetime as dt

import agent_runtime.app as app_module
import pytest
from agent_runtime.framework.agent import QUOTA_CAP_TEXT, run
from agent_runtime.framework.llm import LLMConfig, LLMGatewayError, LLMResponse
from agent_runtime.framework.models import (
    AgentSpec,
    Observation,
    ToolBinding,
    ToolSpec,
    Usage,
)
from agent_runtime.framework.orchestration import _add_usage, run_orchestrated
from agent_runtime.framework.quota import QuotaGuard
from agent_runtime.framework.tools import StaticToolSource, ToolContext
from agent_runtime.quota import (
    QuotaExceeded,
    enforce_quota,
    list_prices,
    list_quotas,
    load_quota_snapshot,
    period_bounds,
    record_usage,
    set_price,
    set_quota,
    usage_summary,
)
from alembic import command
from alembic.config import Config as AlembicConfig
from asgi_lifespan import LifespanManager
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from tests.asgi_utils import alembic_upgrade_async, async_client
from tests.conftest import AGENT_INI, login, register
from tests.fakes import FakeGateway

PREVISION = "d7e8f9a0b1c2"


# ---------------------------------------------------------------------------
# period_bounds
# ---------------------------------------------------------------------------


def test_period_bounds_day_and_month_utc():
    now = dt.datetime(2026, 12, 21, 15, 30, tzinfo=dt.UTC)
    bounds = period_bounds(now)
    assert bounds["daily"] == (
        dt.datetime(2026, 12, 21, tzinfo=dt.UTC),
        dt.datetime(2026, 12, 22, tzinfo=dt.UTC),
    )
    assert bounds["monthly"] == (
        dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
        dt.datetime(2027, 1, 1, tzinfo=dt.UTC),
    )


def test_period_bounds_month_rollover_december():
    now = dt.datetime(2026, 12, 31, 23, 59, tzinfo=dt.UTC)
    start, end = period_bounds(now)["monthly"]
    assert start == dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
    assert end == dt.datetime(2027, 1, 1, tzinfo=dt.UTC)


# ---------------------------------------------------------------------------
# snapshot / quota / usage
# ---------------------------------------------------------------------------


async def test_empty_snapshot_is_zero_and_unlimited(agent_db):
    snap = await load_quota_snapshot(agent_db, 1)
    assert snap.daily_tokens_used == 0
    assert snap.monthly_tokens_used == 0
    assert snap.daily_token_limit is None
    assert snap.monthly_cost_limit is None


async def test_record_usage_cost_calculation(agent_db):
    await set_price(agent_db, "deepseek", "deepseek-chat", 10.0, 20.0, 1.0)
    now = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.UTC)
    rows = await record_usage(
        agent_db,
        user_id=7,
        workspace_id="ws-1",
        session_id="s-1",
        run_id="r-1",
        agent="chat",
        rows=[
            {
                "provider": "deepseek",
                "model": "deepseek-chat",
                "prompt_tokens": 1000,
                "completion_tokens": 500,
                "cached_tokens": 200,
            }
        ],
        now=now,
    )
    assert len(rows) == 1
    assert float(rows[0].cost_usd) == pytest.approx(0.0182)
    assert rows[0].created_at == now


async def test_record_usage_without_price_costs_zero(agent_db):
    rows = await record_usage(
        agent_db,
        user_id=7,
        workspace_id="ws-1",
        session_id="s-1",
        run_id="r-1",
        agent="chat",
        rows=[
            {
                "provider": "deepseek",
                "model": "unknown-model",
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "cached_tokens": 0,
            }
        ],
    )
    assert float(rows[0].cost_usd) == 0.0


async def test_snapshot_aggregates_day_and_month_separately(agent_db):
    day1 = dt.datetime(2026, 11, 30, 10, 0, tzinfo=dt.UTC)
    day2 = dt.datetime(2026, 12, 21, 10, 0, tzinfo=dt.UTC)

    async def add(now, tokens):
        await record_usage(
            agent_db,
            user_id=1,
            workspace_id="ws",
            session_id="s",
            run_id=f"r-{tokens}",
            agent="chat",
            rows=[
                {
                    "provider": "deepseek",
                    "model": "m",
                    "prompt_tokens": tokens,
                    "completion_tokens": 0,
                    "cached_tokens": 0,
                }
            ],
            now=now,
        )

    await add(day1, 100)
    await add(day2, 40)
    await add(day2, 60)

    snap_today = await load_quota_snapshot(agent_db, 1, now=day2)
    assert snap_today.daily_tokens_used == 100
    assert snap_today.monthly_tokens_used == 100

    snap_dec31 = await load_quota_snapshot(
        agent_db, 1, now=dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    )
    assert snap_dec31.monthly_tokens_used == 100


async def test_quota_priority_user_overrides_global(agent_db):
    await set_quota(agent_db, None, "daily", 1000, None)
    await set_quota(agent_db, 5, "daily", 50, None)

    global_snap = await load_quota_snapshot(agent_db, 6)
    assert global_snap.daily_token_limit == 1000

    user_snap = await load_quota_snapshot(agent_db, 5)
    assert user_snap.daily_token_limit == 50

    rows = await list_quotas(agent_db)
    assert len(rows) == 2


async def test_set_quota_upserts_same_user_and_period(agent_db):
    await set_quota(agent_db, 3, "daily", 100, None)
    await set_quota(agent_db, 3, "daily", 200, 1.5)
    rows = await list_quotas(agent_db)
    assert len(rows) == 1
    assert rows[0]["token_limit"] == 200
    assert rows[0]["cost_limit_usd"] == pytest.approx(1.5)


async def test_enforce_quota_raises_at_limit(agent_db):
    await set_quota(agent_db, 1, "daily", 100, None)
    await record_usage(
        agent_db,
        user_id=1,
        workspace_id="ws",
        session_id="s",
        run_id="r",
        agent="chat",
        rows=[
            {
                "provider": "deepseek",
                "model": "m",
                "prompt_tokens": 100,
                "completion_tokens": 0,
                "cached_tokens": 0,
            }
        ],
    )
    with pytest.raises(QuotaExceeded) as info:
        await enforce_quota(agent_db, 1)
    exc = info.value
    assert exc.dimension == "daily_tokens"
    assert exc.limit == 100
    assert exc.used == 100
    assert exc.resets_at.tzinfo is not None
    assert "配额" in str(exc)


async def test_enforce_quota_zero_limit_blocks_immediately(agent_db):
    await set_quota(agent_db, 2, "monthly", 0, None)
    with pytest.raises(QuotaExceeded) as info:
        await enforce_quota(agent_db, 2)
    assert info.value.dimension == "monthly_tokens"


async def test_enforce_quota_cost_limit(agent_db):
    await set_price(agent_db, "deepseek", "m", 1000.0, 0.0, None)
    await set_quota(agent_db, 9, "daily", None, 0.5)
    await record_usage(
        agent_db,
        user_id=9,
        workspace_id="ws",
        session_id="s",
        run_id="r",
        agent="chat",
        rows=[
            {
                "provider": "deepseek",
                "model": "m",
                "prompt_tokens": 1000,  # 1000 * 1000 / 1e6 = 1.0 > 0.5
                "completion_tokens": 0,
                "cached_tokens": 0,
            }
        ],
    )
    with pytest.raises(QuotaExceeded) as info:
        await enforce_quota(agent_db, 9)
    assert info.value.dimension == "daily_cost"


async def test_prices_list_and_upsert(agent_db):
    await set_price(agent_db, "deepseek", "m", 1.0, 2.0, None)
    await set_price(agent_db, "deepseek", "m", 3.0, 4.0, 0.5)
    prices = await list_prices(agent_db)
    assert len(prices) == 1
    row = prices[0]
    assert row["provider"] == "deepseek"
    assert row["model"] == "m"
    assert row["input_per_1m"] == pytest.approx(3.0)
    assert row["cache_hit_per_1m"] == pytest.approx(0.5)


async def test_usage_summary_group_by_model_and_user(agent_db):
    base = dt.datetime(2026, 12, 21, 9, 0, tzinfo=dt.UTC)
    for user, model, tokens in [(1, "m1", 10), (1, "m2", 20), (2, "m1", 30)]:
        await record_usage(
            agent_db,
            user_id=user,
            workspace_id="ws",
            session_id="s",
            run_id=f"r-{user}-{model}",
            agent="chat",
            rows=[
                {
                    "provider": "deepseek",
                    "model": model,
                    "prompt_tokens": tokens,
                    "completion_tokens": 0,
                    "cached_tokens": 0,
                }
            ],
            now=base,
        )
    by_model = await usage_summary(
        agent_db,
        start=base - dt.timedelta(hours=1),
        end=base + dt.timedelta(hours=1),
        group_by="model",
    )
    totals = {row["group"]: row["prompt_tokens"] for row in by_model}
    assert totals == {"m1": 40, "m2": 20}

    by_user = await usage_summary(
        agent_db,
        start=base - dt.timedelta(hours=1),
        end=base + dt.timedelta(hours=1),
        group_by="user",
    )
    totals = {row["group"]: row["prompt_tokens"] for row in by_user}
    assert totals == {1: 30, 2: 30}


async def test_usage_migration_roundtrip(empty_database_url):
    await alembic_upgrade_async(empty_database_url, AGENT_INI, PREVISION)
    cfg = AlembicConfig(AGENT_INI)
    cfg.attributes["url"] = empty_database_url
    await asyncio.to_thread(command.upgrade, cfg, "head")
    engine = create_async_engine(empty_database_url)
    try:
        async with engine.connect() as conn:
            tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        assert {"llm_usage", "usage_quotas", "llm_prices"} <= tables
    finally:
        await engine.dispose()

    await asyncio.to_thread(command.downgrade, cfg, PREVISION)
    engine = create_async_engine(empty_database_url)
    try:
        async with engine.connect() as conn:
            tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        assert {"llm_usage", "usage_quotas", "llm_prices"}.isdisjoint(tables)
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Task 7: QuotaGuard 与运行时逐模型用量
# ---------------------------------------------------------------------------


CONFIG = LLMConfig(
    provider="deepseek",
    base_url="https://api.deepseek.com",
    api_key="sk-test",
    model="deepseek-chat",
)


def _ctx(extra=None):
    return ToolContext(
        token="tok",
        tool_bridge_url="http://client",
        user_id=1,
        session_id="s1",
        agent_name="test",
        extra=extra or {},
    )


def _agent(tools=()):
    return AgentSpec(
        name="test",
        title="测试",
        system_prompt="你是测试",
        tools=ToolBinding(sources=tuple(tools)),
    )


def _messages():
    return [
        {"role": "system", "content": "你是测试"},
        {"role": "user", "content": "帮我"},
    ]


def test_quota_guard_limits_none_never_exceeds():
    guard = QuotaGuard()
    guard.consume("m", "deepseek", {"prompt_tokens": 10**9, "completion_tokens": 10**9})
    assert guard.exceeded() is False


def test_quota_guard_remaining_zero_exceeds():
    guard = QuotaGuard(daily_remaining_tokens=0)
    assert guard.exceeded() is True


def test_quota_guard_consume_tracks_tokens_and_cost():
    guard = QuotaGuard(
        daily_remaining_tokens=100,
        monthly_remaining_tokens=1000,
        daily_remaining_cost=1.0,
        monthly_remaining_cost=10.0,
        prices={("deepseek", "m"): (10.0, 20.0, None)},
    )
    guard.consume(
        "m",
        "deepseek",
        {"prompt_tokens": 100, "completion_tokens": 50, "cache_hit_tokens": 20},
    )
    assert guard.daily_tokens_used == 150
    assert guard.monthly_tokens_used == 150
    assert guard.daily_remaining_tokens == -50
    assert guard.daily_cost_used == pytest.approx(0.002)
    assert guard.daily_remaining_cost == pytest.approx(0.998)
    assert guard.exceeded() is True


def test_quota_guard_unknown_model_cost_zero():
    guard = QuotaGuard(daily_remaining_tokens=1000, prices={})
    guard.consume("m", "deepseek", {"prompt_tokens": 10, "completion_tokens": 5})
    assert guard.daily_cost_used == 0.0
    assert guard.daily_tokens_used == 15
    assert guard.exceeded() is False


async def test_run_blocks_before_model_when_guard_exceeded():
    gateway = FakeGateway([("不应被调用", [])])
    guard = QuotaGuard(daily_remaining_tokens=0)
    result = await run(_agent(), _messages(), gateway, CONFIG, _ctx({"quota_guard": guard}))
    assert result.stop_reason == "quota_exceeded"
    assert result.reply == QUOTA_CAP_TEXT
    assert gateway.seen == []


async def test_run_stops_before_next_model_call_after_quota_consumed():
    async def execute(spec, args, ctx):
        return Observation(ok=True, text="pong")

    source = StaticToolSource("static", [ToolSpec(name="echo", description="echo")], execute)
    gateway = FakeGateway(
        [
            LLMResponse(
                content="",
                tool_calls=[{"name": "echo", "arguments": {}, "id": "c1"}],
                usage={"prompt_tokens": 150, "completion_tokens": 50},
                model="deepseek-chat",
            ),
            LLMResponse(content="不应被调用", model="deepseek-chat"),
        ]
    )
    guard = QuotaGuard(daily_remaining_tokens=100)
    result = await run(_agent([source]), _messages(), gateway, CONFIG, _ctx({"quota_guard": guard}))
    assert result.stop_reason == "quota_exceeded"
    assert result.reply == QUOTA_CAP_TEXT
    assert len(gateway.seen) == 1
    assert guard.daily_tokens_used == 200


async def test_run_records_model_usage_metrics():
    gateway = FakeGateway(
        [
            LLMResponse(
                content="ok",
                usage={
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "cache_hit_tokens": 2,
                },
                model="deepseek-reasoner",
            )
        ]
    )
    result = await run(_agent(), _messages(), gateway, CONFIG, _ctx())
    assert result.metrics.model_usage == {
        "deepseek-reasoner": {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cached_tokens": 2,
            "calls": 1,
        }
    }


# ---------------------------------------------------------------------------
# Task 8: 应用层接线、配额 API、错误映射与用量落账
# ---------------------------------------------------------------------------


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
async def tokens(client):
    await register(client, "quotaadmin")
    await register(client, "quotauser")
    admin = await login(client, "quotaadmin")
    user = await login(client, "quotauser")
    return {
        "admin": admin["access_token"],
        "user": user["access_token"],
        "user_id": user["user"]["id"],
    }


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


async def _set_user_quota(agent_client, tokens, **body):
    return await agent_client.put(
        f"/api/admin/quotas/users/{tokens['user_id']}",
        json={"period": "daily", "token_limit": None, "cost_limit_usd": None, **body},
        headers=_auth(tokens["admin"]),
    )


async def test_quota_exceeded_returns_429_and_sse_error(agent_client, tokens):
    r = await _set_user_quota(agent_client, tokens, token_limit=0)
    assert r.status_code == 200, r.text

    response = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "你好"},
        headers=_auth(tokens["user"]),
    )
    assert response.status_code == 429
    assert response.json()["detail"]["code"] == "quota_exceeded"

    stream = await agent_client.post(
        "/api/agents/chat/chat/stream",
        json={"message": "你好"},
        headers=_auth(tokens["user"]),
    )
    assert stream.status_code == 200
    assert "quota_exceeded" in stream.text


async def test_successful_run_records_usage_and_usage_me(agent_client, agent_gateway, tokens):
    agent_gateway.script.append(
        LLMResponse(
            content="好的",
            usage={"prompt_tokens": 10, "completion_tokens": 5, "cache_hit_tokens": 2},
            model="deepseek-chat",
        )
    )
    response = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "你好"},
        headers=_auth(tokens["user"]),
    )
    assert response.status_code == 200, response.text

    usage = (await agent_client.get("/api/usage/me", headers=_auth(tokens["user"]))).json()
    assert usage["daily"]["tokens_used"] == 15
    assert usage["monthly"]["tokens_used"] == 15
    assert usage["daily"]["cost_used"] == 0.0
    assert usage["daily"]["resets_at"]
    assert usage["daily"]["token_limit"] is None


async def test_admin_quota_api_requires_admin_and_roundtrips(agent_client, tokens):
    forbidden = await agent_client.get("/api/admin/quotas", headers=_auth(tokens["user"]))
    assert forbidden.status_code == 403

    r = await agent_client.put(
        "/api/admin/quotas/global",
        json={"period": "daily", "token_limit": 1000, "cost_limit_usd": None},
        headers=_auth(tokens["admin"]),
    )
    assert r.status_code == 200, r.text
    r = await _set_user_quota(agent_client, tokens, token_limit=50)
    assert r.status_code == 200, r.text

    quotas = (await agent_client.get("/api/admin/quotas", headers=_auth(tokens["admin"]))).json()[
        "quotas"
    ]
    assert any(row["user_id"] is None and row["token_limit"] == 1000 for row in quotas)
    assert any(row["user_id"] == tokens["user_id"] and row["token_limit"] == 50 for row in quotas)

    me = (await agent_client.get("/api/usage/me", headers=_auth(tokens["user"]))).json()
    assert me["daily"]["token_limit"] == 50

    bad = await agent_client.put(
        "/api/admin/quotas/global",
        json={"period": "weekly", "token_limit": 1000},
        headers=_auth(tokens["admin"]),
    )
    assert bad.status_code in (400, 422)


async def test_admin_prices_and_usage_summary(agent_client, agent_gateway, tokens):
    r = await agent_client.put(
        "/api/admin/prices",
        json={
            "provider": "injected",
            "model": "deepseek-chat",
            "input_per_1m": 10,
            "output_per_1m": 20,
            "cache_hit_per_1m": 1,
        },
        headers=_auth(tokens["admin"]),
    )
    assert r.status_code == 200, r.text
    prices = (await agent_client.get("/api/admin/prices", headers=_auth(tokens["admin"]))).json()[
        "prices"
    ]
    assert prices[0]["model"] == "deepseek-chat"

    agent_gateway.script.append(
        LLMResponse(
            content="ok",
            usage={"prompt_tokens": 1000, "completion_tokens": 500, "cache_hit_tokens": 200},
            model="deepseek-chat",
        )
    )
    response = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "你好"},
        headers=_auth(tokens["user"]),
    )
    assert response.status_code == 200, response.text

    me = (await agent_client.get("/api/usage/me", headers=_auth(tokens["user"]))).json()
    assert me["daily"]["cost_used"] == pytest.approx(0.0182)

    summary = (
        await agent_client.get(
            "/api/admin/usage/summary",
            params={"group_by": "model"},
            headers=_auth(tokens["admin"]),
        )
    ).json()
    rows = {row["group"]: row for row in summary["rows"]}
    assert rows["deepseek-chat"]["prompt_tokens"] == 1000
    assert rows["deepseek-chat"]["cost_usd"] == pytest.approx(0.0182)

    bad = await agent_client.put(
        "/api/admin/prices",
        json={
            "provider": "deepseek",
            "model": "m",
            "input_per_1m": -1,
            "output_per_1m": 0,
        },
        headers=_auth(tokens["admin"]),
    )
    assert bad.status_code == 400


async def test_quota_exceeded_mid_run_stops_before_next_model_call(
    agent_client, agent_gateway, tokens, monkeypatch
):
    from agent_runtime.framework.tools import RestMcpProxySource

    async def list_specs(self, ctx):
        return [ToolSpec(name="echo", description="echo")]

    async def execute(self, spec, args, ctx):
        return Observation(ok=True, text="pong")

    monkeypatch.setattr(RestMcpProxySource, "list_specs", list_specs)
    monkeypatch.setattr(RestMcpProxySource, "execute", execute)

    agent_gateway.script.append(
        LLMResponse(
            content="",
            tool_calls=[{"name": "echo", "arguments": {}, "id": "c1"}],
            usage={"prompt_tokens": 20, "completion_tokens": 0},
            model="deepseek-chat",
        )
    )
    agent_gateway.script.append(LLMResponse(content="不应被调用", model="deepseek-chat"))
    r = await _set_user_quota(agent_client, tokens, token_limit=10)
    assert r.status_code == 200, r.text

    response = await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "执行"},
        headers=_auth(tokens["user"]),
    )
    assert response.status_code == 200, response.text
    assert response.json()["reply"] == QUOTA_CAP_TEXT
    assert len(agent_gateway.seen) == 1


async def test_llm_timeout_maps_to_504(agent_client, agent_gateway, tokens, monkeypatch):
    async def raise_timeout(*args, **kwargs):
        raise LLMGatewayError("timeout", "模型调用超时", retryable=True)

    monkeypatch.setattr(agent_gateway, "chat", raise_timeout)
    response = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "你好"},
        headers=_auth(tokens["user"]),
    )
    assert response.status_code == 504
    assert response.json()["detail"]["code"] == "llm_timeout"


class _FallbackInnerGateway:
    """生产网关路径的测试替身：主模型失败、备用模型成功。"""

    def __init__(self):
        self.calls = []

    async def chat(self, messages, tools, config):
        self.calls.append(config.model)
        if config.model == "deepseek-chat":
            raise LLMGatewayError("api", "503", status_code=503)
        return LLMResponse(content="来自备用模型", usage={"prompt_tokens": 3}, model=config.model)

    async def stream_chat(self, messages, tools, config):  # pragma: no cover - 本用例走非流式
        raise NotImplementedError


async def test_production_gateway_wraps_resilience_and_uses_fallback(
    monkeypatch, live_server, agent_database_url, client
):
    import agent_runtime.app as app_module

    async def fake_backend(tool_bridge_url, token, timeout=5.0, *, client=None):
        return {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-test",
            "model": "deepseek-chat",
            "supports_effort": True,
            "fallback_models": ["deepseek-reasoner"],
        }

    inner = _FallbackInnerGateway()
    monkeypatch.setattr(app_module, "fetch_backend_config", fake_backend, raising=False)
    import agent_runtime.config_forward_proxy as proxy_module

    monkeypatch.setattr(proxy_module, "fetch_backend_config", fake_backend)
    monkeypatch.setattr(app_module, "LitellmGateway", lambda: inner)
    monkeypatch.setenv("AGENT_LLM_MAX_ATTEMPTS", "1")
    monkeypatch.setenv("AGENT_LLM_BACKOFF_BASE_SECONDS", "0")

    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setenv("AGENT_APPROVAL_TOKEN_KEY", "test-approval-key-0123456789abcdef")
    app = app_module.create_app(
        llm_gateway=None, checkpointer=InMemorySaver(), store=InMemoryStore()
    )

    await register(client, "fbuser")
    tokens = await login(client, "fbuser")
    async with LifespanManager(app):
        async with async_client(app) as agent_client:
            response = await agent_client.post(
                "/api/agents/chat/chat",
                json={"message": "你好"},
                headers=_auth(tokens["access_token"]),
            )
    assert response.status_code == 200, response.text
    assert response.json()["reply"] == "来自备用模型"
    assert inner.calls == ["deepseek-chat", "deepseek-reasoner"]


# ---------------------------------------------------------------------------
# Final review fixes F1-F6, F8, F14
# ---------------------------------------------------------------------------


def _patch_rest_tools(monkeypatch, specs, *, execute=None):
    from agent_runtime.framework.tools import RestMcpProxySource

    async def list_specs(self, ctx):
        return list(specs)

    async def default_execute(self, spec, args, ctx):
        return Observation(ok=True, text="ok")

    monkeypatch.setattr(RestMcpProxySource, "list_specs", list_specs)
    monkeypatch.setattr(RestMcpProxySource, "execute", execute or default_execute)


async def _start_approval(agent_client, agent_gateway, tokens, monkeypatch, *, usage=None):
    _patch_rest_tools(
        monkeypatch,
        [ToolSpec(name="update_order", description="更新订单", destructive=True)],
    )
    agent_gateway.script.append(
        LLMResponse(
            content="",
            tool_calls=[{"name": "update_order", "arguments": {}, "id": "c1"}],
            usage=usage or {"prompt_tokens": 10, "completion_tokens": 0},
            model="deepseek-chat",
        )
    )
    response = await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "更新"},
        headers=_auth(tokens["user"]),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "requires_approval"
    return body


async def test_review_f1_orchestration_child_inherits_quota_guard():
    planner = AgentSpec(name="planner", title="计划", system_prompt="p")
    executor = AgentSpec(name="executor", title="执行", system_prompt="e")
    registry = {"planner": planner, "executor": executor}
    gateway = FakeGateway(
        [
            LLMResponse(
                content="",
                tool_calls=[
                    {
                        "name": "delegate",
                        "arguments": {"agent": "executor", "task": "做"},
                        "id": "d1",
                    }
                ],
                usage={"prompt_tokens": 150, "completion_tokens": 0},
                model="deepseek-chat",
            )
        ]
    )
    guard = QuotaGuard(daily_remaining_tokens=100)
    messages = [
        {"role": "system", "content": "p"},
        {"role": "user", "content": "请完成任务"},
    ]
    result = await run_orchestrated(
        planner,
        messages,
        gateway,
        CONFIG,
        _ctx({"quota_guard": guard}),
        registry,
        run_id="r-quota",
    )
    assert result.stop_reason == "quota_exceeded"
    # 父模型消耗 150 后超限；delegate 子 agent 不得再发起模型调用。
    assert len(gateway.seen) == 1
    assert guard.daily_tokens_used == 150


def test_review_f2_add_usage_merges_model_usage():
    total = _add_usage(
        Usage(
            prompt_tokens=10,
            model_usage={
                "m1": {"prompt_tokens": 10, "completion_tokens": 1, "cached_tokens": 0, "calls": 1}
            },
        ),
        Usage(
            prompt_tokens=20,
            model_usage={
                "m1": {"prompt_tokens": 20, "completion_tokens": 2, "cached_tokens": 1, "calls": 2},
                "m2": {"prompt_tokens": 5, "completion_tokens": 0, "cached_tokens": 0, "calls": 1},
            },
        ),
    )
    assert total.model_usage == {
        "m1": {"prompt_tokens": 30, "completion_tokens": 3, "cached_tokens": 1, "calls": 3},
        "m2": {"prompt_tokens": 5, "completion_tokens": 0, "cached_tokens": 0, "calls": 1},
    }


async def test_review_f3_approval_pause_records_usage(
    agent_client, agent_gateway, tokens, monkeypatch
):
    await _start_approval(
        agent_client,
        agent_gateway,
        tokens,
        monkeypatch,
        usage={"prompt_tokens": 30, "completion_tokens": 5},
    )
    me = (await agent_client.get("/api/usage/me", headers=_auth(tokens["user"]))).json()
    assert me["daily"]["tokens_used"] == 35


async def test_review_f4_resume_error_records_post_resume_usage(
    agent_client, agent_gateway, tokens, monkeypatch
):
    pending = await _start_approval(
        agent_client,
        agent_gateway,
        tokens,
        monkeypatch,
        usage={"prompt_tokens": 10, "completion_tokens": 0},
    )

    async def fake_resume(agent, gateway, config, ctx, resume_value, **kwargs):
        sink = kwargs.get("usage_sink")
        if sink is not None:
            await sink(
                Usage(
                    prompt_tokens=20,
                    completion_tokens=5,
                    model_usage={
                        "backup-model": {
                            "prompt_tokens": 20,
                            "completion_tokens": 5,
                            "cached_tokens": 0,
                            "calls": 1,
                        }
                    },
                ),
                agent.name,
            )
        raise RuntimeError("resume boom")

    monkeypatch.setattr(app_module, "resume_agent_runtime", fake_resume)
    with pytest.raises(RuntimeError, match="resume boom"):
        await agent_client.post(
            f"/api/agents/general/chat/{pending['session_id']}/approvals/{pending['approval']['id']}",
            json={"decision": "approve"},
            headers=_auth(tokens["user"]),
        )
    me = (await agent_client.get("/api/usage/me", headers=_auth(tokens["user"]))).json()
    assert me["daily"]["tokens_used"] == 35
    summary = (
        await agent_client.get(
            "/api/admin/usage/summary",
            params={"group_by": "model"},
            headers=_auth(tokens["admin"]),
        )
    ).json()["rows"]
    assert any(row["group"] == "backup-model" for row in summary)


async def test_review_f5_quota_rejection_on_approve_does_not_strand_run(
    agent_client, agent_gateway, tokens, monkeypatch
):
    pending = await _start_approval(agent_client, agent_gateway, tokens, monkeypatch)
    r = await _set_user_quota(agent_client, tokens, token_limit=10)
    assert r.status_code == 200, r.text

    denied = await agent_client.post(
        f"/api/agents/general/chat/{pending['session_id']}/approvals/{pending['approval']['id']}",
        json={"decision": "approve"},
        headers=_auth(tokens["user"]),
    )
    assert denied.status_code == 429
    assert denied.json()["detail"]["code"] == "quota_exceeded"

    # 审批仍为 pending：放开配额后可再次批准并完成，不会 409/卡 running。
    r = await _set_user_quota(agent_client, tokens, token_limit=10000)
    assert r.status_code == 200, r.text
    agent_gateway.script.append(LLMResponse(content="完成", model="deepseek-chat"))
    ok = await agent_client.post(
        f"/api/agents/general/chat/{pending['session_id']}/approvals/{pending['approval']['id']}",
        json={"decision": "approve"},
        headers=_auth(tokens["user"]),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "completed"


async def test_review_f6_error_path_records_actual_model(
    agent_client, agent_gateway, tokens, monkeypatch
):
    async def broken_execute(self, spec, args, ctx):
        raise RuntimeError("tool boom")

    _patch_rest_tools(
        monkeypatch,
        [ToolSpec(name="echo", description="echo")],
        execute=broken_execute,
    )
    agent_gateway.script.append(
        LLMResponse(
            content="",
            tool_calls=[{"name": "echo", "arguments": {}, "id": "c1"}],
            usage={"prompt_tokens": 42, "completion_tokens": 0},
            model="backup-model",
        )
    )
    with pytest.raises(RuntimeError, match="tool boom"):
        await agent_client.post(
            "/api/agents/general/chat",
            json={"message": "执行"},
            headers=_auth(tokens["user"]),
        )
    summary = (
        await agent_client.get(
            "/api/admin/usage/summary",
            params={"group_by": "model"},
            headers=_auth(tokens["admin"]),
        )
    ).json()["rows"]
    rows = {row["group"]: row for row in summary}
    assert "backup-model" in rows
    assert rows["backup-model"]["prompt_tokens"] == 42


async def test_review_f14_quota_reject_does_not_create_session(agent_client, tokens):
    r = await _set_user_quota(agent_client, tokens, token_limit=0)
    assert r.status_code == 200, r.text
    response = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "你好"},
        headers=_auth(tokens["user"]),
    )
    assert response.status_code == 429
    workspaces = (await agent_client.get("/api/workspaces", headers=_auth(tokens["user"]))).json()
    default = next(w for w in workspaces if w["is_default"])
    sessions = (
        await agent_client.get(
            f"/api/workspaces/{default['id']}/sessions", headers=_auth(tokens["user"])
        )
    ).json()
    assert sessions == []
