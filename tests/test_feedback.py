"""用户反馈闭环：ORM/迁移、PUT/DELETE upsert、消息历史反馈与管理员导出。"""

from __future__ import annotations

import datetime as dt
import json

import psycopg
import pytest
from agent_runtime.feedback import upsert_feedback
from agent_runtime.models import MessageFeedback
from alembic import command
from alembic.config import Config
from asgi_lifespan import LifespanManager
from sqlalchemy import update

from tests.asgi_utils import async_client
from tests.conftest import AGENT_INI, alembic_upgrade, login, register
from tests.fakes import FakeGateway

PREVIOUS_REVISION = "a2b3c4d5e6f7"


def auth(token):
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
    from agent_runtime.app import create_app as _agent_create_app

    return _agent_create_app(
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
    await register(client, "fbadmin")
    await register(client, "fbuser")
    await register(client, "fbother")
    admin = await login(client, "fbadmin")
    user = await login(client, "fbuser")
    other = await login(client, "fbother")
    return {
        "admin": admin["access_token"],
        "user": user["access_token"],
        "other": other["access_token"],
        "user_id": user["user"]["id"],
        "other_id": other["user"]["id"],
    }


async def _chat(agent_client, gateway, token, message, *, session_id=None, reply):
    gateway.script.append((reply, []))
    payload = {"message": message}
    if session_id:
        payload["session_id"] = session_id
    response = await agent_client.post("/api/agents/chat/chat", json=payload, headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def _messages(agent_client, agent, session_id, token):
    response = await agent_client.get(
        f"/api/agents/{agent}/chat/{session_id}/messages", headers=auth(token)
    )
    assert response.status_code == 200, response.text
    return response.json()


def _feedback_url(agent, session_id, message_id):
    return f"/api/agents/{agent}/chat/{session_id}/messages/{message_id}/feedback"


async def test_feedback_roundtrip_upsert_delete_and_messages_payload(
    agent_client, agent_gateway, tokens
):
    body = await _chat(agent_client, agent_gateway, tokens["user"], "问题一", reply="回答一")
    sid = body["session_id"]
    rows = await _messages(agent_client, "chat", sid, tokens["user"])
    assert [row["role"] for row in rows] == ["user", "assistant"]
    user_msg, assistant_msg = rows
    assert "feedback" not in user_msg
    assert assistant_msg["feedback"] is None
    mid = assistant_msg["id"]
    url = _feedback_url("chat", sid, mid)

    created = await agent_client.put(url, json={"rating": "up"}, headers=auth(tokens["user"]))
    assert created.status_code == 200, created.text
    created_body = created.json()
    assert created_body["message_id"] == mid
    assert created_body["rating"] == "up"
    assert created_body["comment"] is None
    assert created_body["updated_at"]

    rows = await _messages(agent_client, "chat", sid, tokens["user"])
    assert rows[1]["feedback"] == {"rating": "up", "comment": None}
    assert "feedback" not in rows[0]
    # 既有字段保持不变
    assert rows[1]["content"] == "回答一"
    assert rows[1]["created_at"]

    updated = await agent_client.put(
        url,
        json={"rating": "down", "comment": "  答案引用了错误文档  "},
        headers=auth(tokens["user"]),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["rating"] == "down"
    assert updated.json()["comment"] == "答案引用了错误文档"
    assert updated.json()["message_id"] == mid
    rows = await _messages(agent_client, "chat", sid, tokens["user"])
    assert rows[1]["feedback"] == {"rating": "down", "comment": "答案引用了错误文档"}

    # upsert：同一用户同一条消息仍只有一条反馈；空备注归一化为 null
    changed = await agent_client.put(
        url,
        json={"rating": "up", "comment": "   "},
        headers=auth(tokens["user"]),
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["comment"] is None
    rows = await _messages(agent_client, "chat", sid, tokens["user"])
    assert rows[1]["feedback"] == {"rating": "up", "comment": None}

    deleted = await agent_client.delete(url, headers=auth(tokens["user"]))
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}
    # 幂等：不存在也返回 200
    again = await agent_client.delete(url, headers=auth(tokens["user"]))
    assert again.status_code == 200
    assert again.json() == {"deleted": True}
    rows = await _messages(agent_client, "chat", sid, tokens["user"])
    assert rows[1]["feedback"] is None


async def test_feedback_permissions_and_validation(agent_client, agent_gateway, tokens):
    body = await _chat(agent_client, agent_gateway, tokens["user"], "问题一", reply="回答一")
    sid = body["session_id"]
    rows = await _messages(agent_client, "chat", sid, tokens["user"])
    user_mid = rows[0]["id"]
    assistant_mid = rows[1]["id"]
    url = _feedback_url("chat", sid, assistant_mid)

    # 未登录 401
    assert (await agent_client.put(url, json={"rating": "up"})).status_code == 401
    assert (await agent_client.delete(url)).status_code == 401

    # rating 非法 / 缺失 / 类型错误 → 400
    for payload in (
        {"rating": "meh"},
        {"rating": ""},
        {},
        {"rating": None},
        {"rating": 123},
    ):
        response = await agent_client.put(url, json=payload, headers=auth(tokens["user"]))
        assert response.status_code == 400, (payload, response.text)

    bad_comment_type = await agent_client.put(
        url,
        json={"rating": "down", "comment": 123},
        headers=auth(tokens["user"]),
    )
    assert bad_comment_type.status_code == 400

    # comment 超长 → 400；trim 后 1000 字符可接受
    too_long = await agent_client.put(
        url,
        json={"rating": "down", "comment": "x" * 1001},
        headers=auth(tokens["user"]),
    )
    assert too_long.status_code == 400
    trimmed_ok = await agent_client.put(
        url,
        json={"rating": "down", "comment": "  " + "x" * 1000 + "  "},
        headers=auth(tokens["user"]),
    )
    assert trimmed_ok.status_code == 200, trimmed_ok.text
    assert len(trimmed_ok.json()["comment"]) == 1000

    # 他人会话 → 404（PUT/DELETE）
    other_url = _feedback_url("chat", sid, assistant_mid)
    assert (
        await agent_client.put(other_url, json={"rating": "up"}, headers=auth(tokens["other"]))
    ).status_code == 404
    assert (await agent_client.delete(other_url, headers=auth(tokens["other"]))).status_code == 404
    # 他人无法删除原用户的反馈
    rows = await _messages(agent_client, "chat", sid, tokens["user"])
    assert rows[1]["feedback"] == {"rating": "down", "comment": "x" * 1000}

    # user 消息 / 不存在消息 → 404
    assert (
        await agent_client.put(
            _feedback_url("chat", sid, user_mid),
            json={"rating": "up"},
            headers=auth(tokens["user"]),
        )
    ).status_code == 404
    assert (
        await agent_client.delete(
            _feedback_url("chat", sid, user_mid), headers=auth(tokens["user"])
        )
    ).status_code == 404
    assert (
        await agent_client.put(
            _feedback_url("chat", sid, 999999),
            json={"rating": "up"},
            headers=auth(tokens["user"]),
        )
    ).status_code == 404

    # 跨 agent / 未知 agent / 未知会话 → 404
    assert (
        await agent_client.put(
            _feedback_url("resume", sid, assistant_mid),
            json={"rating": "up"},
            headers=auth(tokens["user"]),
        )
    ).status_code == 404
    assert (
        await agent_client.put(
            _feedback_url("nope", sid, assistant_mid),
            json={"rating": "up"},
            headers=auth(tokens["user"]),
        )
    ).status_code == 404
    assert (
        await agent_client.put(
            _feedback_url("chat", "missing-session", assistant_mid),
            json={"rating": "up"},
            headers=auth(tokens["user"]),
        )
    ).status_code == 404

    # 消息不属于路径中的会话 → 404
    second = await _chat(agent_client, agent_gateway, tokens["user"], "另一会话", reply="另一回答")
    sid2 = second["session_id"]
    rows2 = await _messages(agent_client, "chat", sid2, tokens["user"])
    other_session_mid = rows2[1]["id"]
    assert (
        await agent_client.put(
            _feedback_url("chat", sid, other_session_mid),
            json={"rating": "up"},
            headers=auth(tokens["user"]),
        )
    ).status_code == 404
    assert (
        await agent_client.delete(
            _feedback_url("chat", sid, other_session_mid),
            headers=auth(tokens["user"]),
        )
    ).status_code == 404


async def test_feedback_is_scoped_to_current_user(agent_client, agent_gateway, tokens, agent_db):
    body = await _chat(agent_client, agent_gateway, tokens["user"], "问题一", reply="回答一")
    sid = body["session_id"]
    rows = await _messages(agent_client, "chat", sid, tokens["user"])
    assistant_mid = rows[1]["id"]

    # 直接落一条其他用户的反馈，验证消息历史只返回当前用户视角
    other_feedback = await upsert_feedback(
        agent_db,
        user_id=tokens["other_id"],
        session_id=sid,
        message_id=assistant_mid,
        rating="down",
        comment="他人的反馈",
    )
    assert other_feedback.id is not None

    rows = await _messages(agent_client, "chat", sid, tokens["user"])
    assert rows[1]["feedback"] is None

    response = await agent_client.put(
        _feedback_url("chat", sid, assistant_mid),
        json={"rating": "up", "comment": "我的反馈"},
        headers=auth(tokens["user"]),
    )
    assert response.status_code == 200, response.text
    rows = await _messages(agent_client, "chat", sid, tokens["user"])
    assert rows[1]["feedback"] == {"rating": "up", "comment": "我的反馈"}


async def test_resume_messages_include_feedback(agent_client, agent_gateway, tokens):
    agent_gateway.script.append(("这是简历建议", []))
    response = await agent_client.post(
        "/api/agents/resume/chat",
        json={"message": "帮我看看简历"},
        headers=auth(tokens["user"]),
    )
    assert response.status_code == 200, response.text
    sid = response.json()["session_id"]
    rows = await _messages(agent_client, "resume", sid, tokens["user"])
    assert rows[1]["role"] == "assistant"
    assert rows[1]["feedback"] is None
    mid = rows[1]["id"]

    # 会话 kind 与路径 agent 不匹配 → 404
    wrong = await agent_client.put(
        _feedback_url("chat", sid, mid),
        json={"rating": "up"},
        headers=auth(tokens["user"]),
    )
    assert wrong.status_code == 404

    saved = await agent_client.put(
        _feedback_url("resume", sid, mid),
        json={"rating": "down", "comment": "建议不准确"},
        headers=auth(tokens["user"]),
    )
    assert saved.status_code == 200, saved.text
    rows = await _messages(agent_client, "resume", sid, tokens["user"])
    assert rows[1]["feedback"] == {"rating": "down", "comment": "建议不准确"}


async def test_admin_feedback_export_ndjson_filtering_and_schema(
    agent_client, agent_gateway, tokens, agent_db
):
    # 会话 1：两轮对话，反馈第二条 assistant 回答
    first = await _chat(agent_client, agent_gateway, tokens["user"], "问题一", reply="回答一")
    sid = first["session_id"]
    await _chat(
        agent_client,
        agent_gateway,
        tokens["user"],
        "问题二",
        session_id=sid,
        reply="回答二",
    )
    rows = await _messages(agent_client, "chat", sid, tokens["user"])
    assert [row["content"] for row in rows] == ["问题一", "回答一", "问题二", "回答二"]
    bad_id = rows[3]["id"]
    down = await agent_client.put(
        _feedback_url("chat", sid, bad_id),
        json={"rating": "down", "comment": "答案引用了错误文档"},
        headers=auth(tokens["user"]),
    )
    assert down.status_code == 200, down.text

    # 会话 2：点赞反馈
    second = await _chat(agent_client, agent_gateway, tokens["user"], "再见", reply="拜拜")
    sid2 = second["session_id"]
    rows2 = await _messages(agent_client, "chat", sid2, tokens["user"])
    up_mid = rows2[1]["id"]
    up = await agent_client.put(
        _feedback_url("chat", sid2, up_mid),
        json={"rating": "up"},
        headers=auth(tokens["user"]),
    )
    assert up.status_code == 200, up.text

    # 非管理员 403；未登录 401
    assert (
        await agent_client.get("/api/admin/feedback/export", headers=auth(tokens["user"]))
    ).status_code == 403
    assert (await agent_client.get("/api/admin/feedback/export")).status_code == 401

    response = await agent_client.get(
        "/api/admin/feedback/export",
        params={"format": "jsonl"},
        headers=auth(tokens["admin"]),
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/x-ndjson; charset=utf-8"
    lines = [line for line in response.text.splitlines() if line.strip()]
    assert len(lines) == 2
    items = [json.loads(line) for line in lines]

    down_item = next(item for item in items if item["metadata"]["rating"] == "down")
    assert set(down_item) == {"id", "kind", "agent", "input", "expected", "metadata"}
    assert down_item["id"] == f"feedback-{down_item['metadata']['feedback_id']}"
    assert down_item["kind"] == "agent"
    assert down_item["agent"] == "chat"
    assert down_item["expected"] is None
    # 截止到触发错误回答的 user 消息，不包含 bad answer 本身
    assert down_item["input"]["messages"] == [
        {"role": "user", "content": "问题一"},
        {"role": "assistant", "content": "回答一"},
        {"role": "user", "content": "问题二"},
    ]
    meta = down_item["metadata"]
    assert set(meta) == {
        "source",
        "rating",
        "comment",
        "session_id",
        "message_id",
        "feedback_id",
        "created_at",
        "bad_answer",
    }
    assert meta["source"] == "feedback"
    assert meta["comment"] == "答案引用了错误文档"
    assert meta["session_id"] == sid
    assert meta["message_id"] == bad_id
    assert isinstance(meta["feedback_id"], int)
    assert meta["bad_answer"] == "回答二"
    dt.datetime.fromisoformat(meta["created_at"])

    up_item = next(item for item in items if item["metadata"]["rating"] == "up")
    assert up_item["input"]["messages"] == [{"role": "user", "content": "再见"}]
    assert up_item["metadata"]["bad_answer"] == "拜拜"
    assert up_item["metadata"]["comment"] is None
    assert up_item["metadata"]["message_id"] == up_mid

    # 按 rating 过滤
    down_resp = await agent_client.get(
        "/api/admin/feedback/export",
        params={"format": "jsonl", "rating": "down"},
        headers=auth(tokens["admin"]),
    )
    assert down_resp.status_code == 200
    down_items = [json.loads(line) for line in down_resp.text.splitlines() if line]
    assert [item["metadata"]["rating"] for item in down_items] == ["down"]

    up_resp = await agent_client.get(
        "/api/admin/feedback/export",
        params={"format": "jsonl", "rating": "up"},
        headers=auth(tokens["admin"]),
    )
    up_items = [json.loads(line) for line in up_resp.text.splitlines() if line]
    assert [item["metadata"]["rating"] for item in up_items] == ["up"]

    # 时间过滤（控制 created_at）
    t_down = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.UTC)
    t_up = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.UTC)
    down_id = down_item["metadata"]["feedback_id"]
    up_id = up_item["metadata"]["feedback_id"]
    await agent_db.execute(
        update(MessageFeedback)
        .where(MessageFeedback.id == down_id)
        .values(created_at=t_down, updated_at=t_down)
    )
    await agent_db.execute(
        update(MessageFeedback)
        .where(MessageFeedback.id == up_id)
        .values(created_at=t_up, updated_at=t_up)
    )
    await agent_db.commit()

    ranged = await agent_client.get(
        "/api/admin/feedback/export",
        params={
            "format": "jsonl",
            "from": "2026-12-09T00:00:00Z",
            "to": "2026-12-11T00:00:00Z",
        },
        headers=auth(tokens["admin"]),
    )
    assert ranged.status_code == 200, ranged.text
    ranged_items = [json.loads(line) for line in ranged.text.splitlines() if line]
    assert [item["metadata"]["feedback_id"] for item in ranged_items] == [down_id]
    assert ranged_items[0]["metadata"]["created_at"] == t_down.isoformat()

    from_only = await agent_client.get(
        "/api/admin/feedback/export",
        params={"format": "jsonl", "from": "2026-12-15T00:00:00Z"},
        headers=auth(tokens["admin"]),
    )
    from_items = [json.loads(line) for line in from_only.text.splitlines() if line]
    assert [item["metadata"]["feedback_id"] for item in from_items] == [up_id]

    to_only = await agent_client.get(
        "/api/admin/feedback/export",
        params={"format": "jsonl", "to": "2026-12-11T00:00:00Z"},
        headers=auth(tokens["admin"]),
    )
    to_items = [json.loads(line) for line in to_only.text.splitlines() if line]
    assert [item["metadata"]["feedback_id"] for item in to_items] == [down_id]

    empty = await agent_client.get(
        "/api/admin/feedback/export",
        params={
            "format": "jsonl",
            "from": "2026-12-11T00:00:00Z",
            "to": "2026-12-15T00:00:00Z",
        },
        headers=auth(tokens["admin"]),
    )
    assert empty.status_code == 200
    assert empty.text == ""

    # 相同 created_at 时按 id 升序稳定排序
    same_time = dt.datetime(2026, 12, 25, 0, 0, tzinfo=dt.UTC)
    await agent_db.execute(
        update(MessageFeedback).values(created_at=same_time, updated_at=same_time)
    )
    await agent_db.commit()
    ordered = await agent_client.get(
        "/api/admin/feedback/export",
        params={"format": "jsonl"},
        headers=auth(tokens["admin"]),
    )
    ordered_items = [json.loads(line) for line in ordered.text.splitlines() if line]
    ids = [item["metadata"]["feedback_id"] for item in ordered_items]
    assert ids == sorted(ids)
    assert set(ids) == {down_id, up_id}

    # 参数校验
    for params in (
        {"format": "xml"},
        {"format": "jsonl", "rating": "meh"},
        {"format": "jsonl", "from": "not-a-date"},
        {
            "format": "jsonl",
            "from": "2026-12-20T00:00:00Z",
            "to": "2026-12-10T00:00:00Z",
        },
    ):
        bad = await agent_client.get(
            "/api/admin/feedback/export",
            params=params,
            headers=auth(tokens["admin"]),
        )
        assert bad.status_code == 400, (params, bad.text)


def _sync_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _connect(url: str) -> psycopg.Connection:
    return psycopg.connect(_sync_url(url), autocommit=True)


def test_feedback_migration_upgrade_downgrade_roundtrip(empty_database_url):
    alembic_upgrade(empty_database_url, AGENT_INI, PREVIOUS_REVISION)
    with _connect(empty_database_url) as conn:
        conn.execute(
            "INSERT INTO workspaces (id, user_id, name, is_default) "
            "VALUES ('w-fb', 1, '反馈工作区', true)"
        )
        conn.execute(
            "INSERT INTO sessions (session_id, user_id, kind, workspace_id) "
            "VALUES ('s-fb', 1, 'chat', 'w-fb')"
        )
        message_id_row = conn.execute(
            "INSERT INTO messages (session_id, role, content) "
            "VALUES ('s-fb', 'assistant', 'bad answer') RETURNING id"
        ).fetchone()
        assert message_id_row is not None
        message_id = message_id_row[0]
        assert conn.execute("SELECT to_regclass('public.message_feedback')").fetchone() == (None,)

    alembic_upgrade(empty_database_url, AGENT_INI, "head")

    with _connect(empty_database_url) as conn:
        assert conn.execute("SELECT to_regclass('public.message_feedback')").fetchone() != (None,)

        columns: dict[str, str] = dict(
            conn.execute(
                "SELECT column_name, data_type || ':' || is_nullable "
                "FROM information_schema.columns "
                "WHERE table_name = 'message_feedback'"
            ).fetchall()
        )
        assert columns == {
            "id": "bigint:NO",
            "user_id": "integer:NO",
            "session_id": "text:NO",
            "message_id": "bigint:NO",
            "rating": "text:NO",
            "comment": "text:YES",
            "created_at": "timestamp with time zone:NO",
            "updated_at": "timestamp with time zone:NO",
        }

        indexes: dict[str, str] = dict(
            conn.execute(
                "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'message_feedback'"
            ).fetchall()
        )
        assert "ix_message_feedback_user_created" in indexes
        assert "user_id" in indexes["ix_message_feedback_user_created"]
        assert "created_at" in indexes["ix_message_feedback_user_created"]
        assert "ix_message_feedback_session_id" in indexes
        assert "session_id" in indexes["ix_message_feedback_session_id"]
        assert "uq_message_feedback_message_user" in indexes
        unique_def = indexes["uq_message_feedback_message_user"].upper()
        assert "UNIQUE" in unique_def
        assert "message_id" in indexes["uq_message_feedback_message_user"]
        assert "user_id" in indexes["uq_message_feedback_message_user"]

        fks: dict[str, str] = dict(
            conn.execute(
                "SELECT conname, confdeltype FROM pg_constraint "
                "WHERE conrelid = 'message_feedback'::regclass AND contype = 'f'"
            ).fetchall()
        )
        assert fks == {
            "fk_message_feedback_session_id": "c",
            "fk_message_feedback_message_id": "c",
        }

        conn.execute(
            "INSERT INTO message_feedback (user_id, session_id, message_id, rating, comment) "
            "VALUES (1, 's-fb', %s, 'up', NULL)",
            (message_id,),
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO message_feedback (user_id, session_id, message_id, rating) "
                "VALUES (1, 's-fb', %s, 'down')",
                (message_id,),
            )
        # 删除消息级联删除反馈
        conn.execute("DELETE FROM messages WHERE id = %s", (message_id,))
        count_row = conn.execute("SELECT count(*) FROM message_feedback").fetchone()
        assert count_row is not None and count_row[0] == 0

        # 删除会话级联删除消息与反馈
        another_row = conn.execute(
            "INSERT INTO messages (session_id, role, content) "
            "VALUES ('s-fb', 'assistant', 'another') RETURNING id"
        ).fetchone()
        assert another_row is not None
        message_id = another_row[0]
        conn.execute(
            "INSERT INTO message_feedback (user_id, session_id, message_id, rating) "
            "VALUES (1, 's-fb', %s, 'down')",
            (message_id,),
        )
        conn.execute("DELETE FROM sessions WHERE session_id = 's-fb'")
        count_row = conn.execute("SELECT count(*) FROM message_feedback").fetchone()
        assert count_row is not None and count_row[0] == 0

    cfg = Config(AGENT_INI)
    cfg.attributes["url"] = empty_database_url
    command.downgrade(cfg, PREVIOUS_REVISION)
    with _connect(empty_database_url) as conn:
        assert conn.execute("SELECT to_regclass('public.message_feedback')").fetchone() == (None,)
        assert conn.execute("SELECT to_regclass('public.messages')").fetchone() != (None,)

    # 回滚后可再次升级
    alembic_upgrade(empty_database_url, AGENT_INI, "head")
    with _connect(empty_database_url) as conn:
        assert conn.execute("SELECT to_regclass('public.message_feedback')").fetchone() != (None,)
