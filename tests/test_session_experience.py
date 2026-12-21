"""变更 K：会话体验（会话搜索、导出、只读分享链接、引用元数据与迁移）。

这些用例走真实 FastAPI 应用 + 真 Hub Server 鉴权（``agent_client``），数据库
使用按用例迁移到 head 的独立库；种子数据通过 ``agent_db`` 直接写入，便于
精确控制标题、时间与消息内容。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json

import psycopg
import pytest
from agent_runtime.models import (
    AgentEvent,
    ChatSession,
    Message,
    SessionShareLink,
)
from alembic import command
from alembic.config import Config
from sqlalchemy import select

from tests.conftest import AGENT_INI, alembic_upgrade, login, register
from tests.fakes import FakeGateway

SHARE_PREVIOUS_REVISION = "e1f2a3b4c5d6"
SHARE_REVISION = "f2b3c4d5e6a7"


# ---------------------------------------------------------------------------
# fixtures 与辅助函数
# ---------------------------------------------------------------------------


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway):
    """隔离工作区根目录的 agent app；LangGraph 使用内存实现。"""
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setenv("AGENT_APPROVAL_TOKEN_KEY", "test-approval-key-0123456789abcdef")
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", str(tmp_path / "wsroot"))
    from agent_runtime.app import create_app

    return create_app(
        llm_gateway=agent_gateway,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def _accounts(client, *names: str) -> tuple[dict[str, str], dict[str, int]]:
    tokens: dict[str, str] = {}
    ids: dict[str, int] = {}
    for name in names:
        await register(client, name)
        data = await login(client, name)
        tokens[name] = data["access_token"]
        ids[name] = data["user"]["id"]
    return tokens, ids


async def _create_workspace(client, token: str, name: str) -> dict:
    response = await client.post("/api/workspaces", json={"name": name}, headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def _add_member(client, token: str, workspace_id: str, user_id: int, role: str = "viewer"):
    response = await client.post(
        f"/api/workspaces/{workspace_id}/members",
        json={"user_id": user_id, "role": role},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _chat(
    agent_client,
    agent_gateway: FakeGateway,
    token: str,
    message: str = "hello",
    *,
    reply: str = "hi",
    reasoning: str = "",
    agent: str = "chat",
    **extra,
) -> dict:
    if reasoning:
        agent_gateway.add(reply, reasoning=reasoning)
    else:
        agent_gateway.script.append((reply, []))
    response = await agent_client.post(
        f"/api/agents/{agent}/chat",
        json={"message": message, **extra},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _messages(agent_client, agent: str, session_id: str, token: str) -> list[dict]:
    response = await agent_client.get(
        f"/api/agents/{agent}/chat/{session_id}/messages", headers=auth(token)
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _seed_session(
    db,
    *,
    session_id: str,
    user_id: int,
    workspace_id: str,
    kind: str = "chat",
    title: str | None = None,
    updated_at: dt.datetime | None = None,
    messages: list[tuple[str, str, dt.datetime | None]] | None = None,
) -> None:
    now = _now()
    db.add(
        ChatSession(
            session_id=session_id,
            user_id=user_id,
            kind=kind,
            workspace_id=workspace_id,
            title=title,
            created_at=updated_at or now,
            updated_at=updated_at or now,
        )
    )
    await db.flush()
    for role, content, created_at in messages or []:
        db.add(
            Message(
                session_id=session_id,
                role=role,
                content=content,
                created_at=created_at or now,
            )
        )
    await db.commit()


# ---------------------------------------------------------------------------
# 1. 会话搜索
# ---------------------------------------------------------------------------


async def test_session_search_permissions_ranking_snippets_and_filters(
    client, agent_client, agent_db
):
    tokens, ids = await _accounts(client, "admin", "owner", "editor", "viewer", "outsider")
    shared = await _create_workspace(agent_client, tokens["owner"], "共享项目")
    await _add_member(agent_client, tokens["owner"], shared["id"], ids["editor"], "editor")
    await _add_member(agent_client, tokens["owner"], shared["id"], ids["viewer"], "viewer")

    outsider_ws = await _create_workspace(agent_client, tokens["outsider"], "外部项目")

    base = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.UTC)
    long_context = "前文" * 40 + "ALPHA 关键字" + "后文" * 40
    await _seed_session(
        agent_db,
        session_id="s-title",
        user_id=ids["owner"],
        workspace_id=shared["id"],
        title="Alpha 报告",
        updated_at=base,
        messages=[
            ("user", long_context, base),
            ("assistant", "回答里的 alpha", base),
        ],
    )
    await _seed_session(
        agent_db,
        session_id="s-message",
        user_id=ids["editor"],
        workspace_id=shared["id"],
        title=None,
        updated_at=base + dt.timedelta(hours=1),
        messages=[
            ("user", "首条用户标题回退", base),
            ("assistant", "这里提到 alpha 但不含在标题", base),
        ],
    )
    await _seed_session(
        agent_db,
        session_id="s-resume",
        user_id=ids["owner"],
        workspace_id=shared["id"],
        kind="resume",
        title="简历会话",
        updated_at=base + dt.timedelta(hours=2),
        messages=[("user", "alpha 简历内容", base)],
    )
    await _seed_session(
        agent_db,
        session_id="s-percent",
        user_id=ids["owner"],
        workspace_id=shared["id"],
        title="折扣",
        updated_at=base + dt.timedelta(hours=3),
        messages=[
            ("user", "折扣是 100% 退款", base),
            ("assistant", "另有 1000 退款", base),
        ],
    )
    await _seed_session(
        agent_db,
        session_id="s-other",
        user_id=ids["owner"],
        workspace_id=shared["id"],
        title="无关",
        updated_at=base + dt.timedelta(hours=4),
        messages=[("user", "没有匹配", base)],
    )
    await _seed_session(
        agent_db,
        session_id="s-outsider",
        user_id=ids["outsider"],
        workspace_id=outsider_ws["id"],
        title="Alpha 私有",
        updated_at=base + dt.timedelta(hours=5),
        messages=[("user", "alpha 私密内容", base)],
    )

    # owner 搜索：标题命中优先，其次按 updated_at 倒序；不泄漏其他用户。
    response = await agent_client.get(
        "/api/sessions/search",
        params={"q": "alpha"},
        headers=auth(tokens["owner"]),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["query"] == "alpha"
    assert data["total"] == 3
    assert data["limit"] == 20 and data["offset"] == 0
    rows = data["items"]
    assert [row["session_id"] for row in rows] == ["s-title", "s-resume", "s-message"]
    by_id = {row["session_id"]: row for row in rows}
    assert by_id["s-title"]["title"] == "Alpha 报告"
    assert by_id["s-title"]["agent"] == "chat"
    assert by_id["s-title"]["workspace_id"] == shared["id"]
    assert by_id["s-title"]["match_count"] == 3  # 标题命中 1 + 两条消息各命中 1
    assert "ALPHA" in by_id["s-title"]["snippet"]
    assert by_id["s-title"]["snippet"].startswith("…")
    assert by_id["s-title"]["updated_at"].startswith("2026-12-20T12:00:00")
    # 标题为空回退首条用户消息
    assert by_id["s-message"]["title"] == "首条用户标题回退"
    assert by_id["s-message"]["match_count"] == 1
    assert "alpha" in by_id["s-message"]["snippet"]
    assert by_id["s-resume"]["agent"] == "resume"

    # 大小写不敏感
    upper = await agent_client.get(
        "/api/sessions/search", params={"q": "ALPHA"}, headers=auth(tokens["owner"])
    )
    assert upper.status_code == 200
    assert [row["session_id"] for row in upper.json()["items"]] == [
        "s-title",
        "s-resume",
        "s-message",
    ]

    # 共享成员（editor/viewer）也能搜索同一工作区；非成员 admin 无隐式访问。
    for name in ("editor", "viewer"):
        result = await agent_client.get(
            "/api/sessions/search", params={"q": "alpha"}, headers=auth(tokens[name])
        )
        assert result.status_code == 200, result.text
        assert [row["session_id"] for row in result.json()["items"]] == [
            "s-title",
            "s-resume",
            "s-message",
        ]
    outsider_result = await agent_client.get(
        "/api/sessions/search", params={"q": "alpha"}, headers=auth(tokens["outsider"])
    )
    assert outsider_result.status_code == 200
    assert [row["session_id"] for row in outsider_result.json()["items"]] == ["s-outsider"]
    admin_result = await agent_client.get(
        "/api/sessions/search", params={"q": "alpha"}, headers=auth(tokens["admin"])
    )
    assert admin_result.status_code == 200
    assert admin_result.json()["total"] == 0

    # 过滤：workspace_id / agent
    scoped = await agent_client.get(
        "/api/sessions/search",
        params={"q": "alpha", "workspace_id": shared["id"], "agent": "chat"},
        headers=auth(tokens["owner"]),
    )
    assert scoped.status_code == 200
    assert [row["session_id"] for row in scoped.json()["items"]] == ["s-title", "s-message"]

    other_ws = await agent_client.get(
        "/api/sessions/search",
        params={"q": "alpha", "workspace_id": outsider_ws["id"]},
        headers=auth(tokens["owner"]),
    )
    assert other_ws.status_code == 200
    assert other_ws.json()["items"] == []

    # 时间过滤 [from, to)，按 updated_at
    ranged = await agent_client.get(
        "/api/sessions/search",
        params={
            "q": "alpha",
            "from": "2026-12-20T13:30:00Z",
            "to": "2026-12-20T15:00:00Z",
        },
        headers=auth(tokens["owner"]),
    )
    assert ranged.status_code == 200
    assert [row["session_id"] for row in ranged.json()["items"]] == ["s-resume"]

    # 分页：total 保持总数
    page1 = await agent_client.get(
        "/api/sessions/search",
        params={"q": "alpha", "limit": 1, "offset": 0},
        headers=auth(tokens["owner"]),
    )
    page2 = await agent_client.get(
        "/api/sessions/search",
        params={"q": "alpha", "limit": 1, "offset": 1},
        headers=auth(tokens["owner"]),
    )
    assert page1.json()["total"] == page2.json()["total"] == 3
    assert [row["session_id"] for row in page1.json()["items"]] == ["s-title"]
    assert [row["session_id"] for row in page2.json()["items"]] == ["s-resume"]
    assert page2.json()["offset"] == 1

    # LIKE 通配符按字面匹配：`%` 不会把“1000”也匹配进来
    percent = await agent_client.get(
        "/api/sessions/search", params={"q": "100%"}, headers=auth(tokens["owner"])
    )
    assert percent.status_code == 200, percent.text
    assert [row["session_id"] for row in percent.json()["items"]] == ["s-percent"]

    # 从共享工作区移除 viewer 后即时失去搜索可见性
    removed = await agent_client.delete(
        f"/api/workspaces/{shared['id']}/members/{ids['viewer']}",
        headers=auth(tokens["owner"]),
    )
    assert removed.status_code == 200, removed.text
    after_remove = await agent_client.get(
        "/api/sessions/search", params={"q": "alpha"}, headers=auth(tokens["viewer"])
    )
    assert after_remove.status_code == 200
    assert after_remove.json()["items"] == []


async def test_session_search_validation_and_api_key_auth(client, agent_client, agent_db):
    tokens, ids = await _accounts(client, "owner", "keyuser")
    response = await agent_client.get("/api/sessions/search", params={"q": "x"})
    assert response.status_code == 401

    for params, status, code in (
        ({}, 400, "invalid_query"),
        ({"q": ""}, 400, "invalid_query"),
        ({"q": "   "}, 400, "invalid_query"),
        ({"q": "x" * 201}, 400, "invalid_query"),
        ({"q": "ok", "from": "not-a-time"}, 400, "invalid_request"),
        (
            {"q": "ok", "from": "2026-12-21T00:00:00Z", "to": "2026-12-20T00:00:00Z"},
            400,
            "invalid_request",
        ),
        ({"q": "ok", "agent": "ghost"}, 400, "invalid_agent"),
    ):
        result = await agent_client.get(
            "/api/sessions/search", params=params, headers=auth(tokens["owner"])
        )
        assert result.status_code == status, (params, result.text)
        assert result.json()["detail"]["code"] == code

    for params in ({"q": "ok", "limit": 0}, {"q": "ok", "limit": 51}, {"q": "ok", "offset": -1}):
        result = await agent_client.get(
            "/api/sessions/search", params=params, headers=auth(tokens["owner"])
        )
        assert result.status_code == 422, (params, result.text)

    # chat 作用域 API Key 可用；非 chat 作用域被拒
    created = await agent_client.post(
        "/api/api-keys",
        json={"name": "search-key", "scopes": ["chat"]},
        headers=auth(tokens["owner"]),
    )
    assert created.status_code == 200, created.text
    raw_key = created.json()["key"]
    ok = await agent_client.get(
        "/api/sessions/search", params={"q": "hello"}, headers={"X-API-Key": raw_key}
    )
    assert ok.status_code == 200, ok.text
    denied = await agent_client.get(
        "/api/sessions/search",
        params={"q": "hello"},
        headers={"X-API-Key": "ak_invalid"},
    )
    assert denied.status_code == 401
    ws_key = await agent_client.post(
        "/api/api-keys",
        json={"name": "ws-key", "scopes": ["workspaces"]},
        headers=auth(tokens["owner"]),
    )
    assert ws_key.status_code == 200
    scope_denied = await agent_client.get(
        "/api/sessions/search",
        params={"q": "hello"},
        headers={"X-API-Key": ws_key.json()["key"]},
    )
    assert scope_denied.status_code == 403
    assert scope_denied.json()["detail"]["code"] == "insufficient_scope"


# ---------------------------------------------------------------------------
# 2. 会话导出
# ---------------------------------------------------------------------------


async def test_session_export_markdown_json_permissions_and_redaction(
    client, agent_client, agent_gateway, agent_db
):
    tokens, ids = await _accounts(client, "owner", "viewer", "outsider")
    shared = await _create_workspace(agent_client, tokens["owner"], "导出项目")
    await _add_member(agent_client, tokens["owner"], shared["id"], ids["viewer"], "viewer")

    body = await _chat(
        agent_client,
        agent_gateway,
        tokens["owner"],
        "请总结 密码：secret123",
        reply="答案包含 api_key=sk-abcdef123456 与 Bearer abcdefghij",
        reasoning="思考里有密码：topsecret",
        workspace_id=shared["id"],
    )
    sid = body["session_id"]
    await agent_client.patch(
        f"/api/agents/chat/chat/{sid}/title",
        json={"title": "导出标题"},
        headers=auth(tokens["owner"]),
    )
    rows = await _messages(agent_client, "chat", sid, tokens["owner"])
    assistant_id = rows[1]["id"]
    feedback = await agent_client.put(
        f"/api/agents/chat/chat/{sid}/messages/{assistant_id}/feedback",
        json={"rating": "down", "comment": "需要改进 password=xyz999"},
        headers=auth(tokens["owner"]),
    )
    assert feedback.status_code == 200, feedback.text

    # 种子工具事件（含参数与结果），导出只给摘要且脱敏
    now = _now()
    agent_db.add_all(
        [
            AgentEvent(
                session_id=sid,
                run_id=None,
                agent="chat",
                kind="tool_call",
                payload={
                    "kind": "tool_call",
                    "tool_name": "read_file",
                    "arguments": {"path": "a.txt", "password": "hunter2"},
                },
                created_at=now,
            ),
            AgentEvent(
                session_id=sid,
                run_id=None,
                agent="chat",
                kind="tool_result",
                payload={
                    "kind": "tool_result",
                    "tool_name": "read_file",
                    "ok": True,
                    "text": "文件内容 secret=topsecretvalue",
                    "trust": "untrusted",
                    "source": "workspace",
                    "duration_ms": 12.5,
                },
                created_at=now + dt.timedelta(seconds=1),
            ),
        ]
    )
    await agent_db.commit()

    md = await agent_client.get(
        f"/api/agents/chat/chat/{sid}/export",
        params={"format": "md"},
        headers=auth(tokens["viewer"]),
    )
    assert md.status_code == 200, md.text
    assert md.headers["content-type"].startswith("text/markdown")
    disposition = md.headers["content-disposition"]
    assert "attachment" in disposition
    assert ".md" in disposition and "/" not in disposition and "\r" not in disposition
    text = md.text
    assert "# 导出标题" in text
    assert sid in text
    assert "请总结" in text
    assert "答案包含" in text
    assert "思考里有密码" in text
    assert "工具与事件" in text
    assert "read_file" in text
    for leaked in ("secret123", "sk-abcdef123456", "topsecret", "hunter2", "xyz999", "abcdefghij"):
        assert leaked not in text, leaked
    assert "[REDACTED]" in text

    # viewer 不是反馈作者：导出中不包含 owner 的反馈
    viewer_md = await agent_client.get(
        f"/api/agents/chat/chat/{sid}/export",
        params={"format": "md"},
        headers=auth(tokens["viewer"]),
    )
    assert viewer_md.status_code == 200
    assert "需要改进" not in viewer_md.text

    exported_json = await agent_client.get(
        f"/api/agents/chat/chat/{sid}/export",
        params={"format": "json"},
        headers=auth(tokens["owner"]),
    )
    assert exported_json.status_code == 200, exported_json.text
    assert exported_json.headers["content-type"].startswith("application/json")
    assert ".json" in exported_json.headers["content-disposition"]
    data = exported_json.json()
    assert data["session"]["session_id"] == sid
    assert data["session"]["agent"] == "chat"
    assert data["session"]["workspace_id"] == shared["id"]
    assert data["session"]["title"] == "导出标题"
    assert [item["role"] for item in data["messages"]] == ["user", "assistant"]
    assistant = data["messages"][1]
    assert "topsecret" not in assistant["reasoning"]
    assert assistant["feedback"]["rating"] == "down"
    assert "[REDACTED]" in assistant["feedback"]["comment"]
    kinds = [event["kind"] for event in data["events"]]
    assert kinds == ["tool_call", "tool_result"]
    assert data["events"][1]["tool_name"] == "read_file"
    assert data["events"][1]["ok"] is True
    raw = json.dumps(data, ensure_ascii=False)
    for leaked in ("secret123", "sk-abcdef123456", "topsecret", "hunter2", "xyz999"):
        assert leaked not in raw, leaked
    assert data["exported_at"]

    # 默认 format=md
    default = await agent_client.get(
        f"/api/agents/chat/chat/{sid}/export", headers=auth(tokens["owner"])
    )
    assert default.status_code == 200
    assert default.headers["content-type"].startswith("text/markdown")

    # 非法格式 400；未登录 401；非成员 404；不存在/agent 不匹配 404
    bad = await agent_client.get(
        f"/api/agents/chat/chat/{sid}/export",
        params={"format": "pdf"},
        headers=auth(tokens["owner"]),
    )
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "invalid_format"
    assert (await agent_client.get(f"/api/agents/chat/chat/{sid}/export")).status_code == 401
    assert (
        await agent_client.get(
            f"/api/agents/chat/chat/{sid}/export", headers=auth(tokens["outsider"])
        )
    ).status_code == 404
    assert (
        await agent_client.get(
            "/api/agents/chat/chat/no-such/export", headers=auth(tokens["owner"])
        )
    ).status_code == 404
    assert (
        await agent_client.get(
            f"/api/agents/resume/chat/{sid}/export", headers=auth(tokens["owner"])
        )
    ).status_code == 404

    # resume 会话走同一通用路径导出与分享
    await _seed_session(
        agent_db,
        session_id="s-resume-export",
        user_id=ids["owner"],
        workspace_id=shared["id"],
        kind="resume",
        title="简历会话",
        messages=[("user", "优化简历", None), ("assistant", "已优化", None)],
    )
    resume_export = await agent_client.get(
        "/api/agents/resume/chat/s-resume-export/export",
        params={"format": "json"},
        headers=auth(tokens["owner"]),
    )
    assert resume_export.status_code == 200, resume_export.text
    resume_data = resume_export.json()
    assert resume_data["session"]["agent"] == "resume"
    assert [item["role"] for item in resume_data["messages"]] == ["user", "assistant"]
    resume_share = await agent_client.post(
        "/api/agents/resume/chat/s-resume-export/share-links",
        json={},
        headers=auth(tokens["owner"]),
    )
    assert resume_share.status_code == 200, resume_share.text
    resume_public = await agent_client.get(f"/api/shared/sessions/{resume_share.json()['token']}")
    assert resume_public.status_code == 200, resume_public.text
    assert resume_public.json()["session"]["agent"] == "resume"


# ---------------------------------------------------------------------------
# 3. 只读分享链接
# ---------------------------------------------------------------------------


async def test_share_links_lifecycle_public_transcript_and_cascade(
    client, agent_client, agent_gateway, agent_db
):
    tokens, ids = await _accounts(client, "owner", "editor", "viewer", "outsider")
    shared = await _create_workspace(agent_client, tokens["owner"], "分享项目")
    await _add_member(agent_client, tokens["owner"], shared["id"], ids["editor"], "editor")
    await _add_member(agent_client, tokens["owner"], shared["id"], ids["viewer"], "viewer")

    body = await _chat(
        agent_client,
        agent_gateway,
        tokens["owner"],
        "分享问题 password=secret123",
        reply="分享回答",
        reasoning="内部推理内容",
        workspace_id=shared["id"],
    )
    sid = body["session_id"]

    # 工具消息、事件与审批细节不能出现在公开 transcript
    now = _now()
    agent_db.add_all(
        [
            Message(session_id=sid, role="tool", content="审批 save_resume：已批准（内部细节）"),
            AgentEvent(
                session_id=sid,
                run_id=None,
                agent="chat",
                kind="tool_call",
                payload={
                    "kind": "tool_call",
                    "tool_name": "save_resume",
                    "arguments": {"secret_arg": "must-not-leak"},
                },
                created_at=now,
            ),
        ]
    )
    await agent_db.commit()

    base = f"/api/agents/chat/chat/{sid}/share-links"
    created = await agent_client.post(base, json={}, headers=auth(tokens["owner"]))
    assert created.status_code == 200, created.text
    payload = created.json()
    token = payload["token"]
    assert isinstance(token, str) and len(token) >= 32
    assert payload["url"] == f"/shared/{token}"
    assert payload["session_id"] == sid
    assert payload["revoked_at"] is None
    assert payload["expires_at"] is None
    assert payload["created_by"] == ids["owner"]
    link_id = payload["id"]

    # 库里只有哈希，没有明文 token；列表脱敏
    row = await agent_db.get(SessionShareLink, link_id)
    assert row is not None
    assert row.token_hash == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert row.token_hash != token
    stored_text = " ".join(
        str(value) for value in (row.id, row.session_id, row.created_by, row.token_hash)
    )
    assert token not in stored_text

    listed = await agent_client.get(base, headers=auth(tokens["viewer"]))
    assert listed.status_code == 200, listed.text
    items = listed.json()
    assert len(items) == 1
    assert "token" not in items[0] and "token_hash" not in items[0]
    assert items[0]["id"] == link_id
    assert items[0]["active"] is True

    # 公开只读接口：不需要鉴权，不泄漏内部字段/推理/工具参数/指标
    public = await agent_client.get(f"/api/shared/sessions/{token}")
    assert public.status_code == 200, public.text
    transcript = public.json()
    assert transcript["session"]["title"] == "分享问题 password=[REDACTED]"
    assert transcript["session"]["agent"] == "chat"
    assert transcript["session"]["created_at"]
    assert transcript["expires_at"] is None
    assert [m["role"] for m in transcript["messages"]] == ["user", "assistant"]
    assert transcript["messages"][0]["content"] == "分享问题 password=[REDACTED]"
    assert transcript["messages"][1]["content"] == "分享回答"
    assert "created_at" in transcript["messages"][0]
    public_raw = json.dumps(transcript, ensure_ascii=False)
    for leaked in (
        "secret123",
        "内部推理内容",
        "must-not-leak",
        "内部细节",
        "save_resume",
        "workspace_id",
        "user_id",
    ):
        assert leaked not in public_raw, leaked
    assert "reasoning" not in transcript["messages"][1]

    # 编辑者可创建与撤销；viewer 可列出但不能创建/撤销；非成员 404
    editor_created = await agent_client.post(base, json={}, headers=auth(tokens["editor"]))
    assert editor_created.status_code == 200, editor_created.text
    editor_link_id = editor_created.json()["id"]
    viewer_create = await agent_client.post(base, json={}, headers=auth(tokens["viewer"]))
    assert viewer_create.status_code == 403
    assert viewer_create.json()["detail"]["code"] == "workspace_forbidden"
    viewer_revoke = await agent_client.delete(f"{base}/{link_id}", headers=auth(tokens["viewer"]))
    assert viewer_revoke.status_code == 403
    assert (
        await agent_client.post(base, json={}, headers=auth(tokens["outsider"]))
    ).status_code == 404
    assert (await agent_client.get(base, headers=auth(tokens["outsider"]))).status_code == 404
    assert (await agent_client.post(base, json={})).status_code == 401
    # agent 不匹配
    wrong_agent = await agent_client.post(
        f"/api/agents/resume/chat/{sid}/share-links", json={}, headers=auth(tokens["owner"])
    )
    assert wrong_agent.status_code == 404

    # expires_in_hours 校验
    for bad_body in (
        {"expires_in_hours": 0},
        {"expires_in_hours": -1},
        {"expires_in_hours": 721},
        {"expires_in_hours": True},
        {"expires_in_hours": "24"},
    ):
        bad = await agent_client.post(base, json=bad_body, headers=auth(tokens["owner"]))
        assert bad.status_code == 400, (bad_body, bad.text)

    expiring = await agent_client.post(
        base, json={"expires_in_hours": 2}, headers=auth(tokens["owner"])
    )
    assert expiring.status_code == 200, expiring.text
    expires_at = dt.datetime.fromisoformat(expiring.json()["expires_at"])
    assert expires_at > _now() + dt.timedelta(hours=1)

    # 撤销（editor 撤销 owner 链接）→ 公开访问 404；列表保留 revoked_at；幂等
    revoked = await agent_client.delete(f"{base}/{link_id}", headers=auth(tokens["editor"]))
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked_at"] is not None
    assert (await agent_client.get(f"/api/shared/sessions/{token}")).status_code == 404
    again = await agent_client.delete(f"{base}/{link_id}", headers=auth(tokens["editor"]))
    assert again.status_code == 200
    assert again.json()["revoked_at"] == revoked.json()["revoked_at"]
    listed_after = await agent_client.get(base, headers=auth(tokens["owner"]))
    assert all(item["id"] != link_id for item in listed_after.json())
    listed_history = await agent_client.get(
        base, params={"include_revoked": "true"}, headers=auth(tokens["owner"])
    )
    revoked_item = next(item for item in listed_history.json() if item["id"] == link_id)
    assert revoked_item["revoked_at"] is not None
    assert revoked_item["active"] is False

    # 过期链接访问 404
    expiring_token = expiring.json()["token"]
    expiring_row = await agent_db.get(SessionShareLink, expiring.json()["id"])
    assert expiring_row is not None
    expiring_row.expires_at = _now() - dt.timedelta(seconds=1)
    await agent_db.commit()
    assert (await agent_client.get(f"/api/shared/sessions/{expiring_token}")).status_code == 404

    # 错误 token 404
    assert (await agent_client.get("/api/shared/sessions/not-a-token")).status_code == 404
    assert (await agent_client.get(f"/api/shared/sessions/{token}x")).status_code == 404

    # 共享链接是持有者能力：创建者被移出工作区/权限变化后仍可访问（文档已注明）
    removed = await agent_client.delete(
        f"/api/workspaces/{shared['id']}/members/{ids['editor']}", headers=auth(tokens["owner"])
    )
    assert removed.status_code == 200, removed.text
    editor_public = await agent_client.get(f"/api/shared/sessions/{editor_created.json()['token']}")
    assert editor_public.status_code == 200, editor_public.text

    # 删除会话级联删除分享链接，公开访问 404
    session_row = await agent_db.get(ChatSession, sid)
    assert session_row is not None
    await agent_db.delete(session_row)
    await agent_db.commit()
    remaining = (
        await agent_db.scalars(select(SessionShareLink).where(SessionShareLink.session_id == sid))
    ).all()
    assert remaining == []
    assert (
        await agent_client.get(f"/api/shared/sessions/{editor_created.json()['token']}")
    ).status_code == 404
    assert (
        await agent_client.delete(f"{base}/{editor_link_id}", headers=auth(tokens["owner"]))
    ).status_code == 404


# ---------------------------------------------------------------------------
# 4. 迁移往返与表约束
# ---------------------------------------------------------------------------


def _sync_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _connect(url: str) -> psycopg.Connection:
    return psycopg.connect(_sync_url(url), autocommit=True)


def test_share_links_migration_roundtrip_and_constraints(empty_database_url):
    url = empty_database_url
    alembic_upgrade(url, AGENT_INI, SHARE_PREVIOUS_REVISION)
    with _connect(url) as conn:
        assert conn.execute("SELECT to_regclass('public.session_share_links')").fetchone() == (
            None,
        )
        conn.execute(
            "INSERT INTO workspaces (id, user_id, name, is_default) "
            "VALUES ('w-share', 1, '分享', true)"
        )
        conn.execute(
            "INSERT INTO sessions (session_id, user_id, kind, workspace_id) "
            "VALUES ('s-share', 1, 'chat', 'w-share')"
        )

    alembic_upgrade(url, AGENT_INI, SHARE_REVISION)
    with _connect(url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            SHARE_REVISION,
        )
        columns = dict(
            conn.execute(
                "SELECT column_name, data_type || ':' || is_nullable "
                "FROM information_schema.columns WHERE table_name = 'session_share_links'"
            ).fetchall()
        )
        assert columns == {
            "id": "bigint:NO",
            "session_id": "text:NO",
            "created_by": "integer:NO",
            "token_hash": "text:NO",
            "expires_at": "timestamp with time zone:YES",
            "revoked_at": "timestamp with time zone:YES",
            "created_at": "timestamp with time zone:NO",
        }
        indexes = dict(
            conn.execute(
                "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'session_share_links'"
            ).fetchall()
        )
        assert "uq_session_share_links_token_hash" in indexes
        assert "UNIQUE" in indexes["uq_session_share_links_token_hash"].upper()
        assert "ix_session_share_links_session_id" in indexes
        assert "ix_session_share_links_created_by" in indexes
        fks = dict(
            conn.execute(
                "SELECT conname, confdeltype FROM pg_constraint "
                "WHERE conrelid = 'session_share_links'::regclass AND contype = 'f'"
            ).fetchall()
        )
        assert fks == {"fk_session_share_links_session_id": "c"}

        link_id = conn.execute(
            "INSERT INTO session_share_links (session_id, created_by, token_hash) "
            "VALUES ('s-share', 1, 'hash-1') RETURNING id"
        ).fetchone()
        assert link_id is not None
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO session_share_links (session_id, created_by, token_hash) "
                "VALUES ('s-share', 1, 'hash-1')"
            )
        conn.execute("DELETE FROM sessions WHERE session_id = 's-share'")
        assert conn.execute("SELECT count(*) FROM session_share_links").fetchone() == (0,)

    cfg = Config(AGENT_INI)
    cfg.attributes["url"] = url
    command.downgrade(cfg, SHARE_PREVIOUS_REVISION)
    with _connect(url) as conn:
        assert conn.execute("SELECT to_regclass('public.session_share_links')").fetchone() == (
            None,
        )
        assert conn.execute("SELECT to_regclass('public.sessions')").fetchone() != (None,)

    alembic_upgrade(url, AGENT_INI, SHARE_REVISION)
    with _connect(url) as conn:
        assert conn.execute("SELECT to_regclass('public.session_share_links')").fetchone() == (
            "session_share_links",
        )
