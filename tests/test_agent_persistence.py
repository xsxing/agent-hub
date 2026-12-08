"""P1 持久化单元测试：迁移、RunStore、EventStore 与两种 FileStore（异步）。"""

import asyncio
import datetime as dt
import json

import pytest
from agent_runtime.extensions import build_engine
from agent_runtime.framework.models import (
    AssistantMessageEvent,
    ErrorEvent,
    FinishEvent,
    HandoffEvent,
    ToolCallEvent,
    ToolResultEvent,
    Usage,
    UserMessageEvent,
)
from agent_runtime.framework.persistence import (
    DbFileStore,
    EventStore,
    FileStore,
    LocalFileStore,
    RunStore,
    SessionBusy,
)
from agent_runtime.history import create_session
from agent_runtime.models import AgentEvent, AgentFile, AgentRun
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select, update


async def _create_session(db, user_id, kind="chat"):
    """测试辅助：先确保默认工作区，再创建归属它的会话。"""
    from agent_runtime.workspaces.service import ensure_default_workspace_id

    workspace_id = await ensure_default_workspace_id(user_id, db)
    return await create_session(user_id, kind, workspace_id, session=db)


AGENT_INI = "agent-runtime/agent_runtime/alembic.ini"
NEW_TABLES = {"agent_runs", "agent_events", "agent_files"}


def _alembic_config(url: str) -> Config:
    cfg = Config(AGENT_INI)
    cfg.attributes["url"] = url
    return cfg


# ---------------------------------------------------------------------------
# 3.1 迁移
# ---------------------------------------------------------------------------


async def test_migration_creates_tables_and_indexes(agent_database_url):
    engine, _factory = build_engine(agent_database_url)
    try:
        async with engine.connect() as conn:
            table_names = await conn.run_sync(lambda c: inspect(c).get_table_names())
            assert NEW_TABLES <= set(table_names)

            run_indexes = await conn.run_sync(
                lambda c: {i["name"]: i for i in inspect(c).get_indexes("agent_runs")}
            )
            assert "uq_agent_runs_running_session" in run_indexes
            running_index = run_indexes["uq_agent_runs_running_session"]
            assert running_index["unique"] is True
            assert running_index["column_names"] == ["session_id"]

            event_indexes = await conn.run_sync(
                lambda c: {i["name"]: i for i in inspect(c).get_indexes("agent_events")}
            )
            assert "ix_agent_events_session_id_id" in event_indexes
            assert event_indexes["ix_agent_events_session_id_id"]["column_names"] == [
                "session_id",
                "id",
            ]

            file_unique = await conn.run_sync(
                lambda c: {u["name"] for u in inspect(c).get_unique_constraints("agent_files")}
            )
            assert "uq_agent_files_session_path" in file_unique
    finally:
        await engine.dispose()


async def test_migration_upgrade_and_downgrade_roundtrip(empty_database_url):
    cfg = _alembic_config(empty_database_url)
    await asyncio.to_thread(command.upgrade, cfg, "head")
    engine, _factory = build_engine(empty_database_url)
    try:
        async with engine.connect() as conn:
            table_names = await conn.run_sync(lambda c: inspect(c).get_table_names())
        assert NEW_TABLES <= set(table_names)
    finally:
        await engine.dispose()

    await asyncio.to_thread(command.downgrade, cfg, "base")
    engine, _factory = build_engine(empty_database_url)
    try:
        async with engine.connect() as conn:
            table_names = await conn.run_sync(lambda c: inspect(c).get_table_names())
        assert NEW_TABLES.isdisjoint(table_names)
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 3.2 RunStore
# ---------------------------------------------------------------------------


async def test_run_store_lifecycle_and_recreate(agent_db):
    sid = await _create_session(agent_db, 1, "chat")
    store = RunStore(agent_db)

    run_id = await store.start(sid, "chat")
    row = await agent_db.get(AgentRun, run_id)
    assert row is not None
    assert row.session_id == sid
    assert row.agent == "chat"
    assert row.status == "running"
    assert row.cancel_requested is False
    assert row.started_at.tzinfo is not None
    assert row.finished_at is None

    current = await store.get(sid)
    assert current is not None
    assert current["id"] == run_id
    assert current["status"] == "running"

    with pytest.raises(SessionBusy):
        await store.start(sid, "chat")

    usage = Usage(
        prompt_tokens=3,
        completion_tokens=4,
        total_tokens=7,
        cost=0.001,
        latency_ms=12.5,
        llm_calls=1,
    )
    await store.finish(run_id, "completed", usage)
    agent_db.expire_all()
    row = await agent_db.get(AgentRun, run_id)
    assert row.status == "completed"
    assert row.finished_at is not None and row.finished_at.tzinfo is not None
    assert row.metrics["total_tokens"] == 7
    assert row.metrics["llm_calls"] == 1

    current = await store.get(sid)
    assert current["status"] == "completed"
    assert current["metrics"]["cost"] == pytest.approx(0.001)

    new_run_id = await store.start(sid, "chat")
    assert new_run_id != run_id
    agent_db.expire_all()
    assert (await agent_db.get(AgentRun, new_run_id)).status == "running"


async def test_run_store_finish_accepts_dict_and_rejects_running(agent_db):
    sid = await _create_session(agent_db, 2, "resume")
    store = RunStore(agent_db)
    run_id = await store.start(sid, "resume")

    await store.finish(run_id, "error", {"message": "boom"})
    agent_db.expire_all()
    assert (await agent_db.get(AgentRun, run_id)).metrics == {"message": "boom"}

    with pytest.raises(ValueError):
        await store.finish(run_id, "running")


async def test_run_store_cancel_flag_is_idempotent(agent_db):
    sid = await _create_session(agent_db, 3, "chat")
    store = RunStore(agent_db)
    run_id = await store.start(sid, "chat")

    assert await store.is_cancelled(run_id) is False
    assert await store.request_cancel(sid) is True
    assert await store.is_cancelled(run_id) is True

    await store.finish(run_id, "cancelled")
    assert await store.is_cancelled(run_id) is True
    assert await store.request_cancel(sid) is False
    assert (await store.get(sid))["status"] == "cancelled"


async def test_concurrent_start_only_one_wins(agent_database_url):
    engine, factory = build_engine(agent_database_url)
    try:
        async with factory() as setup:
            sid = await _create_session(setup, 4, "chat")

        barrier = asyncio.Barrier(2)
        outcomes: list[str] = []

        async def attempt() -> None:
            async with factory() as session:
                await barrier.wait()
                try:
                    await RunStore(session).start(sid, "chat")
                    outcomes.append("started")
                except SessionBusy:
                    outcomes.append("busy")

        await asyncio.gather(attempt(), attempt())
        assert sorted(outcomes) == ["busy", "started"]

        async with factory() as check:
            running = (
                await check.scalars(
                    select(AgentRun).where(
                        AgentRun.session_id == sid,
                        AgentRun.status == "running",
                    )
                )
            ).all()
        assert len(running) == 1
    finally:
        await engine.dispose()


async def _finish_run_with_metrics(
    db,
    sid: str,
    metrics: dict,
    *,
    started_at: dt.datetime,
    status: str = "completed",
) -> str:
    """辅助：完成一次运行并固定 started_at，便于验证排序。"""
    store = RunStore(db)
    run_id = await store.start(sid, "chat")
    await store.finish(run_id, status, metrics)
    await db.execute(update(AgentRun).where(AgentRun.id == run_id).values(started_at=started_at))
    await db.commit()
    return run_id


async def test_run_store_usage_aggregates_cache_tokens_before_rate(agent_db):
    """多运行先累加 token 再算命中率，而不是平均各次运行的比例。"""
    sid = await _create_session(agent_db, 20, "chat")
    base = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    await _finish_run_with_metrics(
        agent_db,
        sid,
        {
            "prompt_tokens": 1000,
            "cache_hit_tokens": 900,
            "cache_miss_tokens": 100,
            "cache_write_tokens": 50,
            "cost_basis": "cache_aware",
            "cache_reset_reasons": ["compression", "memory_changed"],
        },
        started_at=base,
    )
    await _finish_run_with_metrics(
        agent_db,
        sid,
        {
            "prompt_tokens": 10,
            "cache_hit_tokens": 0,
            "cache_miss_tokens": 10,
            "cache_write_tokens": 5,
            "cost_basis": "upper_bound",
            "cache_reset_reasons": ["compression"],
        },
        started_at=base + dt.timedelta(seconds=1),
    )

    usage = await RunStore(agent_db).usage(sid)
    assert usage["prompt_tokens"] == 1010
    assert usage["cache_hit_tokens"] == 900
    assert usage["cache_miss_tokens"] == 110
    assert usage["cache_write_tokens"] == 55
    assert usage["cache_hit_rate"] == pytest.approx(900 / 1010)
    assert usage["cache_hit_rate"] != pytest.approx(0.45)  # 不是 (0.9 + 0.0) / 2
    assert usage["cost_basis"] == "upper_bound"
    assert usage["cache_reset_reasons"] == {"compression": 2, "memory_changed": 1}


async def test_run_store_usage_falls_back_to_hit_over_prompt(agent_db):
    """缺少 cache_miss_tokens 时按 hit / prompt_tokens 计算。"""
    sid = await _create_session(agent_db, 21, "chat")
    base = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    await _finish_run_with_metrics(
        agent_db,
        sid,
        {"prompt_tokens": 200, "cache_hit_tokens": 50},
        started_at=base,
    )

    usage = await RunStore(agent_db).usage(sid)
    assert usage["cache_hit_tokens"] == 50
    assert usage["cache_miss_tokens"] == 0
    assert usage["cache_hit_rate"] == pytest.approx(0.25)
    assert usage["cost_basis"] is None
    assert usage["cache_reset_reasons"] == {}


async def test_run_store_usage_omits_hit_rate_when_not_computable(agent_db):
    """没有任何缓存上报或没有 prompt token 时不返回命中率。"""
    sid = await _create_session(agent_db, 22, "chat")
    base = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    await _finish_run_with_metrics(
        agent_db,
        sid,
        {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105, "llm_calls": 1},
        started_at=base,
    )
    await _finish_run_with_metrics(agent_db, sid, {}, started_at=base + dt.timedelta(seconds=1))

    usage = await RunStore(agent_db).usage(sid)
    assert usage["prompt_tokens"] == 100
    assert "cache_hit_rate" not in usage
    assert usage["cache_hit_tokens"] == 0
    assert usage["cache_miss_tokens"] == 0


async def test_run_store_previous_metrics_excludes_current_and_picks_latest_terminal(agent_db):
    sid = await _create_session(agent_db, 23, "chat")
    base = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    await _finish_run_with_metrics(agent_db, sid, {"n": 1}, started_at=base)
    second = await _finish_run_with_metrics(
        agent_db, sid, {"n": 2}, started_at=base + dt.timedelta(seconds=1)
    )
    third = await _finish_run_with_metrics(
        agent_db,
        sid,
        {"n": 3},
        started_at=base + dt.timedelta(seconds=2),
        status="error",
    )
    # 更新的 running 运行不是终态，不应被选中
    store = RunStore(agent_db)
    running = await store.start(sid, "chat")
    await agent_db.execute(
        update(AgentRun)
        .where(AgentRun.id == running)
        .values(started_at=base + dt.timedelta(seconds=3))
    )
    await agent_db.commit()

    assert await store.previous_metrics(sid) == {"n": 3}
    assert await store.previous_metrics(sid, exclude_run_id=third) == {"n": 2}
    assert await store.previous_metrics(sid, exclude_run_id=second) == {"n": 3}


async def test_run_store_previous_metrics_none_without_terminal_run(agent_db):
    sid = await _create_session(agent_db, 24, "chat")
    store = RunStore(agent_db)

    assert await store.previous_metrics(sid) is None
    await store.start(sid, "chat")
    assert await store.previous_metrics(sid) is None


# ---------------------------------------------------------------------------
# 3.3 EventStore
# ---------------------------------------------------------------------------


def _sample_events(sid: str, run_id: str) -> list:
    common = {"session_id": sid, "run_id": run_id, "agent": "chat"}
    return [
        UserMessageEvent(content="你好", **common),
        AssistantMessageEvent(content="你好，有什么可以帮你？", **common),
        ToolCallEvent(
            tool_name="list_resumes", arguments={"page": 1}, tool_call_id="call-1", **common
        ),
        ToolResultEvent(
            tool_name="list_resumes", tool_call_id="call-1", ok=True, text="[]", **common
        ),
        ErrorEvent(error_kind="api", message="模型暂时不可用", **common),
        HandoffEvent(from_agent="planner", to_agent="executor", reason="执行", **common),
        FinishEvent(stop_reason="completed", usage=Usage(total_tokens=9), **common),
    ]


async def test_event_store_append_ordered_and_deserializes(agent_db):
    sid = await _create_session(agent_db, 5, "chat")
    run_id = await RunStore(agent_db).start(sid, "chat")
    store = EventStore(agent_db)

    ids = [await store.append(event) for event in _sample_events(sid, run_id)]
    assert all(isinstance(i, int) for i in ids)
    assert ids == sorted(ids)

    events = await store.list(sid)
    assert len(events) == 7
    assert [e.kind for e in events] == [
        "user_message",
        "assistant_message",
        "tool_call",
        "tool_result",
        "error",
        "handoff",
        "finish",
    ]
    assert [e.id for e in events] == ids
    assert isinstance(events[0], UserMessageEvent)
    assert isinstance(events[6], FinishEvent)
    assert events[6].usage.total_tokens == 9
    assert events[0].created_at.tzinfo is not None


async def test_event_store_pagination_does_not_lose_events(agent_db):
    sid = await _create_session(agent_db, 6, "chat")
    run_id = await RunStore(agent_db).start(sid, "chat")
    store = EventStore(agent_db)

    expected = [
        await store.append(
            UserMessageEvent(session_id=sid, run_id=run_id, agent="chat", content=f"第 {i} 条")
        )
        for i in range(7)
    ]

    collected: list[int] = []
    page_sizes: list[int] = []
    after_id = 0
    while True:
        page = await store.list(sid, after_id=after_id, limit=3)
        if not page:
            break
        page_sizes.append(len(page))
        collected.extend(event.id for event in page)
        after_id = page[-1].id

    assert page_sizes == [3, 3, 1]
    assert collected == expected

    tail = await store.list(sid, after_id=expected[3], limit=100)
    assert [event.id for event in tail] == expected[4:]

    assert await store.list(sid, after_id=expected[-1]) == []
    assert await store.list(sid, after_id=0, limit=0) == []


async def test_event_store_isolates_sessions(agent_db):
    sid_a = await _create_session(agent_db, 7, "chat")
    sid_b = await _create_session(agent_db, 8, "chat")
    run_a = await RunStore(agent_db).start(sid_a, "chat")
    run_b = await RunStore(agent_db).start(sid_b, "chat")
    store = EventStore(agent_db)

    await store.append(UserMessageEvent(session_id=sid_a, run_id=run_a, agent="chat", content="A"))
    await store.append(UserMessageEvent(session_id=sid_b, run_id=run_b, agent="chat", content="B"))

    events_a = await store.list(sid_a)
    events_b = await store.list(sid_b)
    assert [e.content for e in events_a] == ["A"]
    assert [e.content for e in events_b] == ["B"]


async def test_event_payload_contains_no_credentials(agent_db):
    sid = await _create_session(agent_db, 9, "chat")
    run_id = await RunStore(agent_db).start(sid, "chat")
    store = EventStore(agent_db)

    await store.append(
        UserMessageEvent(session_id=sid, run_id=run_id, agent="chat", content="普通消息")
    )
    await store.append(
        ToolCallEvent(
            session_id=sid,
            run_id=run_id,
            agent="chat",
            tool_name="get_resume",
            arguments={"id": 1},
            tool_call_id="call-2",
        )
    )

    rows = (await agent_db.scalars(select(AgentEvent).where(AgentEvent.session_id == sid))).all()
    dumped = json.dumps([row.payload for row in rows], ensure_ascii=False)
    assert "sk-" not in dumped
    assert "Bearer" not in dumped
    assert "authorization" not in dumped.lower()
    assert "api_key" not in dumped.lower()

    for row in rows:
        assert row.payload["session_id"] == sid
        assert row.payload["run_id"] == run_id
        assert row.created_at.tzinfo is not None


# ---------------------------------------------------------------------------
# 3.4 FileStore：DbFileStore
# ---------------------------------------------------------------------------


async def test_db_file_store_isolation_upsert_and_missing(agent_db):
    sid_a = await _create_session(agent_db, 10, "chat")
    sid_b = await _create_session(agent_db, 11, "chat")
    store = DbFileStore(agent_db)
    assert isinstance(store, FileStore)

    assert await store.read(sid_a, "notes/a.txt") is None
    assert await store.exists(sid_a, "notes/a.txt") is False
    assert await store.list(sid_a) == []

    await store.write(sid_a, "notes/a.txt", b"hello", "text/plain")
    await store.write(sid_a, "notes/b.txt", b"world")
    assert await store.read(sid_a, "notes/a.txt") == b"hello"
    assert await store.exists(sid_a, "notes/b.txt") is True
    assert await store.list(sid_a) == ["notes/a.txt", "notes/b.txt"]
    assert await store.list(sid_a, prefix="notes/a") == ["notes/a.txt"]

    assert await store.read(sid_b, "notes/a.txt") is None
    assert await store.exists(sid_b, "notes/a.txt") is False
    assert await store.list(sid_b) == []

    await store.write(sid_a, "notes/a.txt", b"hello v2", "text/markdown")
    assert await store.read(sid_a, "notes/a.txt") == b"hello v2"
    rows = (
        await agent_db.scalars(
            select(AgentFile).where(
                AgentFile.session_id == sid_a,
                AgentFile.path == "notes/a.txt",
            )
        )
    ).all()
    assert len(rows) == 1
    assert rows[0].size == len(b"hello v2")
    assert rows[0].content_type == "text/markdown"
    assert isinstance(rows[0].updated_at, dt.datetime)

    await store.write(sid_b, "notes/a.txt", "B 的内容".encode())
    assert await store.read(sid_a, "notes/a.txt") == b"hello v2"
    assert await store.read(sid_b, "notes/a.txt") == "B 的内容".encode()

    assert await store.read(sid_a, "nope.txt") is None
    assert await store.exists(sid_a, "nope.txt") is False
    assert await store.delete(sid_a, "nope.txt") is False
    assert await store.delete(sid_a, "notes/a.txt") is True
    assert await store.read(sid_a, "notes/a.txt") is None
    assert await store.delete(sid_a, "notes/a.txt") is False


# ---------------------------------------------------------------------------
# 3.4 FileStore：LocalFileStore
# ---------------------------------------------------------------------------


async def test_local_file_store_isolation_and_roundtrip(tmp_path):
    store = LocalFileStore(tmp_path / "root")
    assert isinstance(store, FileStore)

    sid_a, sid_b = "session-a", "session-b"
    assert await store.read(sid_a, "dir/a.txt") is None
    assert await store.exists(sid_a, "dir/a.txt") is False
    assert await store.list(sid_a) == []

    await store.write(sid_a, "dir/a.txt", b"alpha", "text/plain")
    await store.write(sid_a, "dir/sub/b.txt", b"beta")
    assert (tmp_path / "root" / sid_a / "dir/a.txt").read_bytes() == b"alpha"
    assert await store.read(sid_a, "dir/a.txt") == b"alpha"
    assert await store.exists(sid_a, "dir/sub/b.txt") is True
    assert await store.list(sid_a) == ["dir/a.txt", "dir/sub/b.txt"]
    assert await store.list(sid_a, prefix="dir/sub") == ["dir/sub/b.txt"]

    assert await store.read(sid_b, "dir/a.txt") is None
    await store.write(sid_b, "dir/a.txt", b"B")
    assert await store.read(sid_a, "dir/a.txt") == b"alpha"
    assert await store.read(sid_b, "dir/a.txt") == b"B"
    assert await store.list(sid_b) == ["dir/a.txt"]

    assert await store.read(sid_a, "missing.txt") is None
    assert await store.delete(sid_a, "missing.txt") is False
    assert await store.delete(sid_a, "dir/a.txt") is True
    assert await store.exists(sid_a, "dir/a.txt") is False
    assert await store.list(sid_a) == ["dir/sub/b.txt"]


async def test_local_file_store_rejects_path_escape(tmp_path):
    store = LocalFileStore(tmp_path / "root")
    sid = "session-1"

    bad_paths = ("../escape.txt", "a/../../escape.txt", "/etc/passwd", "")
    for bad in bad_paths:
        with pytest.raises(ValueError):
            await store.write(sid, bad, b"x")
        with pytest.raises(ValueError):
            await store.read(sid, bad)

    with pytest.raises(ValueError):
        await store.write("../evil-session", "a.txt", b"x")
    with pytest.raises(ValueError):
        await store.read("..", "a.txt")

    session_root = tmp_path / "root" / sid
    session_root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (session_root / "link").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError):
        await store.write(sid, "link/evil.txt", b"pwn")
    with pytest.raises(ValueError):
        await store.read(sid, "link/anything.txt")
    assert not (outside / "evil.txt").exists()
