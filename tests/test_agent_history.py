"""会话与消息存储（agent_runtime.history）的单元测试：直接传绑定测试库的 AsyncSession。"""

import datetime as dt

import pytest
from agent_runtime.history import (
    append_message,
    create_session,
    get_session_row,
    list_messages,
)


async def _create_session(db, user_id, kind="chat"):
    """测试辅助：先确保默认工作区，再创建归属它的会话。"""
    from agent_runtime.workspaces.service import ensure_default_workspace_id

    workspace_id = await ensure_default_workspace_id(user_id, db)
    return await create_session(user_id, kind, workspace_id, session=db)


async def test_create_and_get_session(agent_db):
    sid = await _create_session(agent_db, 1, "chat")
    row = await get_session_row(sid, session=agent_db)
    assert row["user_id"] == 1 and row["kind"] == "chat"
    assert row["session_id"] == sid
    # created_at 由数据库端 now() 填充，且带 UTC 时区
    assert isinstance(row["created_at"], dt.datetime)
    assert row["created_at"].tzinfo is not None
    # 不存在的会话返回 None
    assert await get_session_row("no-such-session", session=agent_db) is None


async def test_create_session_rejects_unknown_kind(agent_db):
    with pytest.raises(ValueError):
        await _create_session(agent_db, 1, "other")


async def test_append_and_list_messages_ordered(agent_db):
    sid = await _create_session(agent_db, 2, "resume")
    await append_message(sid, "user", "第一条", session=agent_db)
    await append_message(sid, "assistant", "第二条", session=agent_db)
    await append_message(sid, "user", "第三条", session=agent_db)

    rows = await list_messages(sid, session=agent_db)
    assert [r["content"] for r in rows] == ["第一条", "第二条", "第三条"]
    assert [r["role"] for r in rows] == ["user", "assistant", "user"]
    # 升序即 id 递增；键齐全；时间列带时区
    assert [r["id"] for r in rows] == sorted(r["id"] for r in rows)
    assert set(rows[0]) == {
        "id",
        "session_id",
        "role",
        "content",
        "reasoning",
        "skills",
        "suggested_actions",
        "session_refs",
        "image_attachments",
        "structured_output",
        "created_at",
    }
    assert all(r["session_id"] == sid for r in rows)
    assert all(r["created_at"].tzinfo is not None for r in rows)


async def test_append_and_list_message_reasoning(agent_db):
    sid = await _create_session(agent_db, 4, "chat")
    await append_message(sid, "assistant", "正文", session=agent_db, reasoning="思考过程")
    await append_message(sid, "user", "下一问", session=agent_db)

    rows = await list_messages(sid, session=agent_db)
    assert rows[0]["content"] == "正文"
    assert rows[0]["reasoning"] == "思考过程"
    # 没有思考内容的消息写入 NULL，旧调用方无需传 reasoning
    assert rows[1]["reasoning"] is None


async def test_append_and_list_message_skills_snapshot(agent_db):
    sid = await _create_session(agent_db, 5, "chat")
    snapshot = [
        {"id": "skill-1", "name": "refund-policy", "title": "退款政策"},
        {"id": "skill-2", "name": "backend-interviewer", "title": "后端面试官"},
    ]
    await append_message(sid, "user", "怎么退款", session=agent_db, skills=snapshot)
    await append_message(sid, "assistant", "好的", session=agent_db)

    rows = await list_messages(sid, session=agent_db)
    # 用户消息保留本轮快照；助手消息不重复落库；旧调用方不传 skills 时为 NULL。
    assert rows[0]["skills"] == snapshot
    assert rows[1]["skills"] is None


async def test_append_and_list_message_session_refs_snapshot(agent_db):
    sid = await _create_session(agent_db, 7, "chat")
    snapshot = [
        {"session_id": "sess-1", "title": "目标公司调研"},
        {"session_id": "sess-2", "title": "面试复盘"},
    ]
    await append_message(sid, "user", "参考这两个会话", session=agent_db, session_refs=snapshot)
    await append_message(sid, "assistant", "好的", session=agent_db)

    rows = await list_messages(sid, session=agent_db)
    # 用户消息保留引用快照；助手消息与旧调用方不传时为 NULL。
    assert rows[0]["session_refs"] == snapshot
    assert rows[1]["session_refs"] is None


async def test_append_and_list_message_suggested_actions(agent_db):
    sid = await _create_session(agent_db, 6, "chat")
    actions = [
        {
            "action": "topic_1",
            "label": "展开讲讲",
            "message": "请展开讲讲 RAG 的检索流程。",
        }
    ]
    await append_message(sid, "user", "什么是 RAG？", session=agent_db)
    await append_message(
        sid, "assistant", "RAG 是检索增强生成。", session=agent_db, suggested_actions=actions
    )
    # 未传或旧调用方写 NULL：读取侧按无建议处理。
    await append_message(sid, "assistant", "旧回复", session=agent_db)

    rows = await list_messages(sid, session=agent_db)
    assert rows[0]["suggested_actions"] is None
    assert rows[1]["suggested_actions"] == actions
    assert rows[2]["suggested_actions"] is None


async def test_messages_suggested_actions_column_migrated(agent_db):
    from sqlalchemy import text

    result = await agent_db.execute(
        text(
            "SELECT is_nullable, data_type FROM information_schema.columns "
            "WHERE table_name = 'messages' AND column_name = 'suggested_actions'"
        )
    )
    row = result.first()
    assert row is not None
    assert row[0] == "YES"  # 可空：旧消息不回填
    assert row[1] == "jsonb"


async def test_messages_session_refs_column_migrated(agent_db):
    from sqlalchemy import text

    result = await agent_db.execute(
        text(
            "SELECT is_nullable, data_type FROM information_schema.columns "
            "WHERE table_name = 'messages' AND column_name = 'session_refs'"
        )
    )
    row = result.first()
    assert row is not None
    assert row[0] == "YES"  # 可空：旧消息不回填，读取侧按无快照处理
    assert row[1] == "jsonb"


async def test_messages_skills_column_migrated(agent_db):
    from sqlalchemy import text

    result = await agent_db.execute(
        text(
            "SELECT is_nullable, data_type FROM information_schema.columns "
            "WHERE table_name = 'messages' AND column_name = 'skills'"
        )
    )
    row = result.first()
    assert row is not None
    assert row[0] == "YES"  # 可空：旧消息不回填，读取侧按无快照处理
    assert row[1] == "jsonb"


async def test_messages_reasoning_column_migrated(agent_db):
    from sqlalchemy import text

    result = await agent_db.execute(
        text(
            "SELECT is_nullable, data_type FROM information_schema.columns "
            "WHERE table_name = 'messages' AND column_name = 'reasoning'"
        )
    )
    row = result.first()
    assert row is not None
    assert row[0] == "YES"  # 可空：旧消息与无思考内容的消息保持兼容
    assert row[1] == "text"


async def test_append_message_rejects_unknown_role(agent_db):
    sid = await _create_session(agent_db, 2, "chat")
    with pytest.raises(ValueError):
        await append_message(sid, "system", "hi", session=agent_db)


async def test_list_messages_limit_keeps_latest(agent_db):
    sid = await _create_session(agent_db, 3, "chat")
    for i in range(5):
        await append_message(sid, "user", f"msg-{i}", session=agent_db)

    rows = await list_messages(sid, limit=2, session=agent_db)
    assert [r["content"] for r in rows] == ["msg-3", "msg-4"]  # 最后 2 条
    assert [r["id"] for r in rows] == sorted(r["id"] for r in rows)  # 仍升序


async def test_list_messages_default_limit_200(agent_db):
    sid = await _create_session(agent_db, 3, "chat")
    for i in range(205):
        await append_message(sid, "user", f"m{i}", session=agent_db)
    rows = await list_messages(sid, session=agent_db)  # 默认 limit=200
    assert len(rows) == 200
    assert rows[0]["content"] == "m5"  # 最旧的 5 条被截掉
    assert rows[-1]["content"] == "m204"


async def test_messages_of_other_sessions_not_listed(agent_db):
    sid_a = await _create_session(agent_db, 1, "chat")
    sid_b = await _create_session(agent_db, 2, "chat")
    await append_message(sid_a, "user", "a 的消息", session=agent_db)
    await append_message(sid_b, "user", "b 的消息", session=agent_db)
    assert [r["content"] for r in await list_messages(sid_a, session=agent_db)] == ["a 的消息"]


async def test_append_and_list_message_image_attachments_and_structured_output(agent_db):
    sid = await _create_session(agent_db, 8, "chat")
    attachments = [
        {
            "asset_id": "asset-1",
            "mime": "image/png",
            "size": 128,
            "detail": "auto",
        }
    ]
    await append_message(sid, "user", "看图", session=agent_db, image_attachments=attachments)
    await append_message(
        sid,
        "assistant",
        '{"name":"Alice"}',
        session=agent_db,
        structured_output={"name": "Alice"},
    )
    rows = await list_messages(sid, session=agent_db)
    assert rows[0]["image_attachments"] == attachments
    assert rows[0]["structured_output"] is None
    assert rows[1]["image_attachments"] is None
    assert rows[1]["structured_output"] == {"name": "Alice"}
    # 旧调用方不传时为 NULL
    await append_message(sid, "assistant", "普通回复", session=agent_db)
    rows = await list_messages(sid, session=agent_db)
    assert rows[-1]["image_attachments"] is None
    assert rows[-1]["structured_output"] is None
