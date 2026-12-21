"""用量账本、配额、价格与运行时 QuotaGuard 测试。"""

import asyncio
import datetime as dt

import pytest
from agent_runtime.framework.agent import QUOTA_CAP_TEXT, run
from agent_runtime.framework.llm import LLMConfig, LLMResponse
from agent_runtime.framework.models import AgentSpec, Observation, ToolBinding, ToolSpec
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
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from tests.asgi_utils import alembic_upgrade_async
from tests.conftest import AGENT_INI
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
