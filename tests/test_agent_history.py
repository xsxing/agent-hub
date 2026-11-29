"""会话与消息存储（agent_runtime.history）的单元测试：直接传绑定测试库的 Session。"""

import datetime as dt

import pytest

from agent_runtime.history import (
    append_message,
    create_session,
    get_session_row,
    list_messages,
)


def test_create_and_get_session(agent_db):
    sid = create_session(1, "chat", session=agent_db)
    row = get_session_row(sid, session=agent_db)
    assert row["user_id"] == 1 and row["kind"] == "chat"
    assert row["session_id"] == sid
    # created_at 由数据库端 now() 填充，且带 UTC 时区
    assert isinstance(row["created_at"], dt.datetime)
    assert row["created_at"].tzinfo is not None
    # 不存在的会话返回 None
    assert get_session_row("no-such-session", session=agent_db) is None


def test_create_session_rejects_unknown_kind(agent_db):
    with pytest.raises(ValueError):
        create_session(1, "other", session=agent_db)


def test_append_and_list_messages_ordered(agent_db):
    sid = create_session(2, "resume", session=agent_db)
    append_message(sid, "user", "第一条", session=agent_db)
    append_message(sid, "assistant", "第二条", session=agent_db)
    append_message(sid, "user", "第三条", session=agent_db)

    rows = list_messages(sid, session=agent_db)
    assert [r["content"] for r in rows] == ["第一条", "第二条", "第三条"]
    assert [r["role"] for r in rows] == ["user", "assistant", "user"]
    # 升序即 id 递增；键齐全；时间列带时区
    assert [r["id"] for r in rows] == sorted(r["id"] for r in rows)
    assert set(rows[0]) == {"id", "session_id", "role", "content", "created_at"}
    assert all(r["session_id"] == sid for r in rows)
    assert all(r["created_at"].tzinfo is not None for r in rows)


def test_append_message_rejects_unknown_role(agent_db):
    sid = create_session(2, "chat", session=agent_db)
    with pytest.raises(ValueError):
        append_message(sid, "system", "hi", session=agent_db)


def test_list_messages_limit_keeps_latest(agent_db):
    sid = create_session(3, "chat", session=agent_db)
    for i in range(5):
        append_message(sid, "user", f"msg-{i}", session=agent_db)

    rows = list_messages(sid, limit=2, session=agent_db)
    assert [r["content"] for r in rows] == ["msg-3", "msg-4"]  # 最后 2 条
    assert [r["id"] for r in rows] == sorted(r["id"] for r in rows)  # 仍升序


def test_list_messages_default_limit_200(agent_db):
    sid = create_session(3, "chat", session=agent_db)
    for i in range(205):
        append_message(sid, "user", f"m{i}", session=agent_db)
    rows = list_messages(sid, session=agent_db)  # 默认 limit=200
    assert len(rows) == 200
    assert rows[0]["content"] == "m5"  # 最旧的 5 条被截掉
    assert rows[-1]["content"] == "m204"


def test_messages_of_other_sessions_not_listed(agent_db):
    sid_a = create_session(1, "chat", session=agent_db)
    sid_b = create_session(2, "chat", session=agent_db)
    append_message(sid_a, "user", "a 的消息", session=agent_db)
    append_message(sid_b, "user", "b 的消息", session=agent_db)
    assert [r["content"] for r in list_messages(sid_a, session=agent_db)] == ["a 的消息"]
