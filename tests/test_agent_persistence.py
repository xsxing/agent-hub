"""P1 持久化单元测试：迁移、RunStore、EventStore 与两种 FileStore。

每个用例使用 conftest 的独立 PostgreSQL 库（``agent_database_url`` 已迁移到
head），直接传绑定测试引擎的 SQLAlchemy Session；并发用例用两条独立会话模拟
两个 worker。这里不经过 Flask 应用。
"""

import datetime as dt
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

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

AGENT_INI = "agent-runtime/agent_runtime/alembic.ini"
NEW_TABLES = {"agent_runs", "agent_events", "agent_files"}


@pytest.fixture
def engine(agent_database_url):
    """绑定到用例库的独立引擎；用完释放。"""
    eng = create_engine(agent_database_url)
    yield eng
    eng.dispose()


@pytest.fixture
def db_session(engine):
    """一个绑定测试库的 Session，模拟普通请求/worker 内的会话。"""
    with Session(bind=engine) as session:
        yield session


def _alembic_config(url: str) -> Config:
    cfg = Config(AGENT_INI)
    cfg.attributes["url"] = url
    return cfg


# ---------------------------------------------------------------------------
# 3.1 迁移
# ---------------------------------------------------------------------------


def test_migration_creates_tables_and_indexes(agent_database_url):
    """迁移到 head 后三张表、事件索引与 running 部分唯一索引都存在。"""
    engine = create_engine(agent_database_url)
    try:
        inspector = inspect(engine)
        assert NEW_TABLES <= set(inspector.get_table_names())

        run_indexes = {i["name"]: i for i in inspector.get_indexes("agent_runs")}
        assert "uq_agent_runs_running_session" in run_indexes
        running_index = run_indexes["uq_agent_runs_running_session"]
        assert running_index["unique"] is True
        assert running_index["column_names"] == ["session_id"]
        # 部分索引：WHERE status = 'running'
        where = running_index.get("dialect_options", {}).get(
            "postgresql_where"
        )
        assert where is not None and "running" in where

        event_indexes = {
            i["name"]: i for i in inspector.get_indexes("agent_events")
        }
        assert "ix_agent_events_session_id_id" in event_indexes
        assert event_indexes["ix_agent_events_session_id_id"]["column_names"] == [
            "session_id",
            "id",
        ]

        uniques = inspector.get_unique_constraints("agent_files")
        assert any(
            u["column_names"] == ["session_id", "path"] for u in uniques
        )

        # TIMESTAMPTZ 列
        run_cols = {c["name"]: c for c in inspector.get_columns("agent_runs")}
        assert run_cols["started_at"]["type"].timezone is True
        assert run_cols["finished_at"]["type"].timezone is True
    finally:
        engine.dispose()


def test_migration_upgrade_and_downgrade_roundtrip(empty_database_url):
    """在独立空库上 head 升级 -> 回退到上一 revision -> 再升级成功。"""
    cfg = _alembic_config(empty_database_url)

    command.upgrade(cfg, "head")
    engine = create_engine(empty_database_url)
    try:
        assert NEW_TABLES <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()

    # 只回退本次新增的迁移；sessions/messages 保留
    command.downgrade(cfg, "b8e4d5f20c61")
    engine = create_engine(empty_database_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert NEW_TABLES.isdisjoint(tables)
        assert {"sessions", "messages"} <= tables
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")
    engine = create_engine(empty_database_url)
    try:
        assert NEW_TABLES <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 3.2 RunStore
# ---------------------------------------------------------------------------


def test_run_store_lifecycle_and_recreate(db_session):
    """start -> running；重复 start 冲突；finish 后可再次 start。"""
    sid = create_session(1, "chat", session=db_session)
    store = RunStore(db_session)

    run_id = store.start(sid, "chat")
    row = db_session.get(AgentRun, run_id)
    assert row is not None
    assert row.session_id == sid
    assert row.agent == "chat"
    assert row.status == "running"
    assert row.cancel_requested is False
    assert row.started_at.tzinfo is not None
    assert row.finished_at is None

    current = store.get(sid)
    assert current is not None
    assert current["id"] == run_id
    assert current["status"] == "running"

    # 同一会话已有 running -> SessionBusy
    with pytest.raises(SessionBusy):
        store.start(sid, "chat")

    usage = Usage(
        prompt_tokens=3,
        completion_tokens=4,
        total_tokens=7,
        cost=0.001,
        latency_ms=12.5,
        llm_calls=1,
    )
    store.finish(run_id, "completed", usage)
    db_session.expire_all()
    row = db_session.get(AgentRun, run_id)
    assert row.status == "completed"
    assert row.finished_at is not None and row.finished_at.tzinfo is not None
    assert row.metrics["total_tokens"] == 7
    assert row.metrics["llm_calls"] == 1

    current = store.get(sid)
    assert current["status"] == "completed"
    assert current["metrics"]["cost"] == pytest.approx(0.001)

    # 终态释放互斥，可以重新创建
    new_run_id = store.start(sid, "chat")
    assert new_run_id != run_id
    db_session.expire_all()
    assert db_session.get(AgentRun, new_run_id).status == "running"


def test_run_store_finish_accepts_dict_and_rejects_running(db_session):
    """finish 接受普通 dict；不允许把运行 finish 回 running。"""
    sid = create_session(2, "resume", session=db_session)
    store = RunStore(db_session)
    run_id = store.start(sid, "resume")

    store.finish(run_id, "error", {"message": "boom"})
    db_session.expire_all()
    assert db_session.get(AgentRun, run_id).metrics == {"message": "boom"}

    with pytest.raises(ValueError):
        store.finish(run_id, "running")


def test_run_store_cancel_flag_is_idempotent(db_session):
    """request_cancel 只更新 running；终态不再修改，is_cancelled 保留标记。"""
    sid = create_session(3, "chat", session=db_session)
    store = RunStore(db_session)
    run_id = store.start(sid, "chat")

    assert store.is_cancelled(run_id) is False
    assert store.request_cancel(sid) is True
    assert store.is_cancelled(run_id) is True

    store.finish(run_id, "cancelled")
    assert store.is_cancelled(run_id) is True
    # 已结束的运行不再被取消请求修改
    assert store.request_cancel(sid) is False
    assert store.get(sid)["status"] == "cancelled"


def test_concurrent_start_only_one_wins(engine):
    """两个“worker”同时为同一会话 start，只有一个成功，另一个 SessionBusy。"""
    with Session(bind=engine) as setup:
        sid = create_session(4, "chat", session=setup)

    barrier = threading.Barrier(2)
    outcomes: dict[int, str] = {}
    unexpected: dict[int, BaseException] = {}

    def attempt(index: int) -> None:
        with Session(bind=engine) as session:
            barrier.wait(timeout=10)
            try:
                RunStore(session).start(sid, "chat")
                outcomes[index] = "started"
            except SessionBusy:
                outcomes[index] = "busy"
            except BaseException as exc:  # pragma: no cover - 失败时给出线索
                unexpected[index] = exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt, i) for i in range(2)]
        for future in futures:
            future.result(timeout=20)

    assert not unexpected, unexpected
    assert sorted(outcomes.values()) == ["busy", "started"]

    with Session(bind=engine) as check:
        running = check.scalars(
            select(AgentRun).where(
                AgentRun.session_id == sid,
                AgentRun.status == "running",
            )
        ).all()
        assert len(running) == 1


# ---------------------------------------------------------------------------
# 3.3 EventStore
# ---------------------------------------------------------------------------


def _sample_events(sid: str, run_id: str) -> list:
    """覆盖全部七种事件类型的安全事件（不含令牌/Key）。"""
    common = {"session_id": sid, "run_id": run_id, "agent": "chat"}
    return [
        UserMessageEvent(content="你好", **common),
        AssistantMessageEvent(content="你好，有什么可以帮你？", **common),
        ToolCallEvent(
            tool_name="list_resumes",
            arguments={"page": 1},
            tool_call_id="call-1",
            **common,
        ),
        ToolResultEvent(
            tool_name="list_resumes",
            tool_call_id="call-1",
            ok=True,
            text="[]",
            **common,
        ),
        ErrorEvent(error_kind="api", message="模型暂时不可用", **common),
        HandoffEvent(
            from_agent="planner", to_agent="executor", reason="执行", **common
        ),
        FinishEvent(
            stop_reason="completed", usage=Usage(total_tokens=9), **common
        ),
    ]


def test_event_store_append_ordered_and_deserializes(db_session):
    """追加后按 id 升序返回，事件类型与字段完整，id 回填。"""
    sid = create_session(5, "chat", session=db_session)
    run_id = RunStore(db_session).start(sid, "chat")
    store = EventStore(db_session)

    ids = [store.append(event) for event in _sample_events(sid, run_id)]
    assert all(isinstance(i, int) for i in ids)
    assert ids == sorted(ids)

    events = store.list(sid)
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
    # 时间列往返后仍是带时区的 datetime
    assert events[0].created_at.tzinfo is not None


def test_event_store_pagination_does_not_lose_events(db_session):
    """按 limit 翻页直至空列表，能拿全事件且顺序不变。"""
    sid = create_session(6, "chat", session=db_session)
    run_id = RunStore(db_session).start(sid, "chat")
    store = EventStore(db_session)

    expected = [
        store.append(
            UserMessageEvent(
                session_id=sid,
                run_id=run_id,
                agent="chat",
                content=f"第 {i} 条",
            )
        )
        for i in range(7)
    ]

    collected: list[int] = []
    page_sizes: list[int] = []
    after_id = 0
    while True:
        page = store.list(sid, after_id=after_id, limit=3)
        if not page:
            break
        page_sizes.append(len(page))
        collected.extend(event.id for event in page)
        after_id = page[-1].id

    assert page_sizes == [3, 3, 1]
    assert collected == expected

    # 直接指定 after_id 只返回其后的记录
    tail = store.list(sid, after_id=expected[3], limit=100)
    assert [event.id for event in tail] == expected[4:]

    # 过大的 after_id / 非正 limit
    assert store.list(sid, after_id=expected[-1]) == []
    assert store.list(sid, after_id=0, limit=0) == []


def test_event_store_isolates_sessions(db_session):
    """不同会话的事件互不可见。"""
    sid_a = create_session(7, "chat", session=db_session)
    sid_b = create_session(8, "chat", session=db_session)
    run_a = RunStore(db_session).start(sid_a, "chat")
    run_b = RunStore(db_session).start(sid_b, "chat")
    store = EventStore(db_session)

    store.append(
        UserMessageEvent(
            session_id=sid_a, run_id=run_a, agent="chat", content="A"
        )
    )
    store.append(
        UserMessageEvent(
            session_id=sid_b, run_id=run_b, agent="chat", content="B"
        )
    )

    events_a = store.list(sid_a)
    events_b = store.list(sid_b)
    assert [e.content for e in events_a] == ["A"]
    assert [e.content for e in events_b] == ["B"]


def test_event_payload_contains_no_credentials(db_session):
    """落库 payload 只有事件字段，不含令牌/API Key/认证头。"""
    sid = create_session(9, "chat", session=db_session)
    run_id = RunStore(db_session).start(sid, "chat")
    store = EventStore(db_session)

    store.append(
        UserMessageEvent(
            session_id=sid, run_id=run_id, agent="chat", content="普通消息"
        )
    )
    store.append(
        ToolCallEvent(
            session_id=sid,
            run_id=run_id,
            agent="chat",
            tool_name="get_resume",
            arguments={"id": 1},
            tool_call_id="call-2",
        )
    )

    rows = db_session.scalars(
        select(AgentEvent).where(AgentEvent.session_id == sid)
    ).all()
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


def test_db_file_store_isolation_upsert_and_missing(db_session):
    """数据库实现按会话隔离、同路径 upsert、缺失文件返回 None/False。"""
    sid_a = create_session(10, "chat", session=db_session)
    sid_b = create_session(11, "chat", session=db_session)
    store = DbFileStore(db_session)
    assert isinstance(store, FileStore)

    assert store.read(sid_a, "notes/a.txt") is None
    assert store.exists(sid_a, "notes/a.txt") is False
    assert store.list(sid_a) == []

    store.write(sid_a, "notes/a.txt", b"hello", "text/plain")
    store.write(sid_a, "notes/b.txt", b"world")
    assert store.read(sid_a, "notes/a.txt") == b"hello"
    assert store.exists(sid_a, "notes/b.txt") is True
    assert store.list(sid_a) == ["notes/a.txt", "notes/b.txt"]
    assert store.list(sid_a, prefix="notes/a") == ["notes/a.txt"]

    # 跨会话隔离：B 看不到、也读不到 A 的文件
    assert store.read(sid_b, "notes/a.txt") is None
    assert store.exists(sid_b, "notes/a.txt") is False
    assert store.list(sid_b) == []

    # 同路径 upsert：内容/size/content_type 更新，行不重复
    store.write(sid_a, "notes/a.txt", b"hello v2", "text/markdown")
    assert store.read(sid_a, "notes/a.txt") == b"hello v2"
    rows = db_session.scalars(
        select(AgentFile).where(
            AgentFile.session_id == sid_a,
            AgentFile.path == "notes/a.txt",
        )
    ).all()
    assert len(rows) == 1
    assert rows[0].size == len(b"hello v2")
    assert rows[0].content_type == "text/markdown"
    assert isinstance(rows[0].updated_at, dt.datetime)

    # B 写同名路径不会覆盖 A
    store.write(sid_b, "notes/a.txt", "B 的内容".encode("utf-8"))
    assert store.read(sid_a, "notes/a.txt") == b"hello v2"
    assert store.read(sid_b, "notes/a.txt") == "B 的内容".encode("utf-8")

    # 缺失与删除
    assert store.read(sid_a, "nope.txt") is None
    assert store.exists(sid_a, "nope.txt") is False
    assert store.delete(sid_a, "nope.txt") is False
    assert store.delete(sid_a, "notes/a.txt") is True
    assert store.read(sid_a, "notes/a.txt") is None
    assert store.delete(sid_a, "notes/a.txt") is False


# ---------------------------------------------------------------------------
# 3.4 FileStore：LocalFileStore
# ---------------------------------------------------------------------------


def test_local_file_store_isolation_and_roundtrip(tmp_path):
    """本地实现落在 <root>/<session>/<path>，跨会话隔离、读写一致。"""
    store = LocalFileStore(tmp_path / "root")
    assert isinstance(store, FileStore)

    sid_a, sid_b = "session-a", "session-b"
    assert store.read(sid_a, "dir/a.txt") is None
    assert store.exists(sid_a, "dir/a.txt") is False
    assert store.list(sid_a) == []

    store.write(sid_a, "dir/a.txt", b"alpha", "text/plain")
    store.write(sid_a, "dir/sub/b.txt", b"beta")
    assert (tmp_path / "root" / sid_a / "dir/a.txt").read_bytes() == b"alpha"
    assert store.read(sid_a, "dir/a.txt") == b"alpha"
    assert store.exists(sid_a, "dir/sub/b.txt") is True
    assert store.list(sid_a) == ["dir/a.txt", "dir/sub/b.txt"]
    assert store.list(sid_a, prefix="dir/sub") == ["dir/sub/b.txt"]

    # 跨会话隔离
    assert store.read(sid_b, "dir/a.txt") is None
    store.write(sid_b, "dir/a.txt", b"B")
    assert store.read(sid_a, "dir/a.txt") == b"alpha"
    assert store.read(sid_b, "dir/a.txt") == b"B"
    assert store.list(sid_b) == ["dir/a.txt"]

    # 缺失/删除
    assert store.read(sid_a, "missing.txt") is None
    assert store.delete(sid_a, "missing.txt") is False
    assert store.delete(sid_a, "dir/a.txt") is True
    assert store.exists(sid_a, "dir/a.txt") is False
    assert store.list(sid_a) == ["dir/sub/b.txt"]


def test_local_file_store_rejects_path_escape(tmp_path):
    """拒绝绝对路径、``..``、非法 session_id 与符号链接逃逸。"""
    store = LocalFileStore(tmp_path / "root")
    sid = "session-1"

    bad_paths = ("../escape.txt", "a/../../escape.txt", "/etc/passwd", "")
    for bad in bad_paths:
        with pytest.raises(ValueError):
            store.write(sid, bad, b"x")
        with pytest.raises(ValueError):
            store.read(sid, bad)

    with pytest.raises(ValueError):
        store.write("../evil-session", "a.txt", b"x")
    with pytest.raises(ValueError):
        store.read("..", "a.txt")

    # 符号链接指向会话根之外：resolve 后越界，读写都被拒
    session_root = tmp_path / "root" / sid
    session_root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (session_root / "link").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError):
        store.write(sid, "link/evil.txt", b"pwn")
    with pytest.raises(ValueError):
        store.read(sid, "link/anything.txt")
    assert not (outside / "evil.txt").exists()
