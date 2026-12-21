"""治理与多租户基础测试：工作区共享、服务 API Key、审计日志与模型密钥轮换。

覆盖变更 E 的全部验收点：
1. 工作区成员 CRUD 与 viewer/editor/owner/admin 权限矩阵；
2. API Key 创建（仅返回一次明文）、认证（Bearer ak_ / X-API-Key）、作用域、
   last_used_at 与撤销；
3. Agent Runtime / Hub Server 审计日志记录、过滤与管理端查询；
4. Hub Server 模型主/备密钥保存、脱敏、轮换与降级；
5. 两套 Alembic 迁移链的 upgrade/downgrade 往返。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import psycopg
import pytest
from agent_runtime.models import ApiKey
from alembic import command
from alembic.config import Config

from tests.conftest import AGENT_INI, SERVER_INI, alembic_upgrade, login, register
from tests.fakes import FakeGateway

AGENT_HEAD_REVISION = "f2b3c4d5e6a7"
AGENT_GOVERNANCE_REVISION = "e1f2a3b4c5d6"
AGENT_PREVIOUS_REVISION = "d9e0f1a2b3c4"
HUB_GOVERNANCE_REVISION = "d0e1f2a3b4c5"
HUB_PREVIOUS_REVISION = "a1b2c3d4e5f7"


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


async def _accounts(client, *names: str) -> tuple[dict[str, str], dict[str, int]]:
    """注册并登录多个用户，返回 (名字 -> access_token, 名字 -> user_id)。"""
    tokens: dict[str, str] = {}
    ids: dict[str, int] = {}
    for name in names:
        await register(client, name)
        data = await login(client, name)
        tokens[name] = data["access_token"]
        ids[name] = data["user"]["id"]
    return tokens, ids


async def _create_workspace(client, token: str, name: str) -> dict[str, Any]:
    response = await client.post("/api/workspaces", json={"name": name}, headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def _create_session(
    client, gateway: FakeGateway, token: str, message: str = "hello", **extra
) -> dict[str, Any]:
    gateway.script.append((f"re:{message}", []))
    response = await client.post(
        "/api/agents/chat/chat",
        json={"message": message, **extra},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _upload(
    client,
    token: str,
    workspace_id: str,
    name: str = "doc.txt",
    content: bytes = b"hello",
    **params: str,
):
    return await client.post(
        f"/api/workspaces/{workspace_id}/files",
        params=params,
        files={"files": (name, content, "text/plain")},
        headers=auth(token),
    )


async def _add_member(client, token: str, workspace_id: str, user_id: int, role: str | None = None):
    body: dict[str, Any] = {"user_id": user_id}
    if role is not None:
        body["role"] = role
    return await client.post(
        f"/api/workspaces/{workspace_id}/members", json=body, headers=auth(token)
    )


# ---------------------------------------------------------------------------
# 1. 工作区共享与权限
# ---------------------------------------------------------------------------


async def test_workspace_members_and_role_permissions(client, agent_client, agent_gateway):
    tokens, ids = await _accounts(client, "admin", "owner", "editor", "viewer", "outsider")
    owner_h = auth(tokens["owner"])
    editor_h = auth(tokens["editor"])
    viewer_h = auth(tokens["viewer"])
    outsider_h = auth(tokens["outsider"])
    admin_h = auth(tokens["admin"])

    workspace = await _create_workspace(agent_client, tokens["owner"], "协作项目")
    ws_id = workspace["id"]
    got = await _upload(agent_client, tokens["owner"], ws_id, "doc.txt", b"owner-file")
    assert got.status_code == 200, got.text
    seeded = await _create_session(
        agent_client, agent_gateway, tokens["owner"], "owner seed", workspace_id=ws_id
    )
    owner_session = seeded["session_id"]

    # 初始成员列表只有隐式 owner
    members = await agent_client.get(f"/api/workspaces/{ws_id}/members", headers=owner_h)
    assert members.status_code == 200, members.text
    assert [(m["user_id"], m["role"]) for m in members.json()] == [(ids["owner"], "owner")]

    # owner 添加 editor / viewer（viewer 角色缺省）
    added_editor = await _add_member(agent_client, tokens["owner"], ws_id, ids["editor"], "editor")
    assert added_editor.status_code == 200, added_editor.text
    assert added_editor.json()["role"] == "editor"
    added_viewer = await _add_member(agent_client, tokens["owner"], ws_id, ids["viewer"])
    assert added_viewer.status_code == 200, added_viewer.text
    assert added_viewer.json()["role"] == "viewer"

    # 成员校验
    assert (
        await _add_member(agent_client, tokens["owner"], ws_id, ids["outsider"], "owner")
    ).json()["detail"]["code"] == "member_invalid"
    assert (
        await _add_member(agent_client, tokens["owner"], ws_id, ids["owner"], "editor")
    ).status_code == 400
    duplicate = await _add_member(agent_client, tokens["owner"], ws_id, ids["editor"], "viewer")
    assert duplicate.status_code == 400
    assert duplicate.json()["detail"]["code"] == "member_exists"
    assert (await _add_member(agent_client, tokens["owner"], ws_id, 0, "viewer")).status_code == 400
    # editor/viewer 不能管理成员；非成员 404
    for token in (tokens["editor"], tokens["viewer"]):
        denied = await _add_member(agent_client, token, ws_id, ids["outsider"])
        assert denied.status_code == 403
        assert denied.json()["detail"]["code"] == "workspace_forbidden"
        removed_denied = await agent_client.delete(
            f"/api/workspaces/{ws_id}/members/{ids['viewer']}", headers=auth(token)
        )
        assert removed_denied.status_code == 403
    outsider_view = await agent_client.get(f"/api/workspaces/{ws_id}/members", headers=outsider_h)
    assert outsider_view.status_code == 404
    outsider_add = await _add_member(agent_client, tokens["outsider"], ws_id, ids["outsider"])
    assert outsider_add.status_code == 404

    # 共享工作区出现在成员的列表中并带 role；owner 显式返回 owner
    for name, role in (("owner", "owner"), ("editor", "editor"), ("viewer", "viewer")):
        listed = await agent_client.get("/api/workspaces", headers=auth(tokens[name]))
        assert listed.status_code == 200
        item = next(row for row in listed.json() if row["id"] == ws_id)
        assert item["role"] == role
        assert item["user_id"] == ids["owner"]

    # viewer 只读：会话/消息/文件/成员/事件/用量/配置读取
    sessions = await agent_client.get(f"/api/workspaces/{ws_id}/sessions", headers=viewer_h)
    assert sessions.status_code == 200
    assert any(row["session_id"] == owner_session for row in sessions.json())
    assert (
        await agent_client.get(f"/api/agents/chat/chat/{owner_session}", headers=viewer_h)
    ).status_code == 200
    assert (
        await agent_client.get(f"/api/agents/chat/chat/{owner_session}/messages", headers=viewer_h)
    ).status_code == 200
    assert (
        await agent_client.get(f"/api/agents/chat/chat/{owner_session}/events", headers=viewer_h)
    ).status_code == 200
    assert (
        await agent_client.get(f"/api/agents/chat/chat/{owner_session}/usage", headers=viewer_h)
    ).status_code == 200
    assert (
        await agent_client.get(
            f"/api/agents/chat/chat/{owner_session}/model-config", headers=viewer_h
        )
    ).status_code == 200
    listing = await agent_client.get(f"/api/workspaces/{ws_id}/files", headers=viewer_h)
    assert listing.status_code == 200
    assert any(entry["name"] == "doc.txt" for entry in listing.json()["entries"])
    download = await agent_client.get(
        f"/api/workspaces/{ws_id}/files/content",
        params={"path": "doc.txt"},
        headers=viewer_h,
    )
    assert download.status_code == 200
    assert download.content == b"owner-file"
    member_list = await agent_client.get(f"/api/workspaces/{ws_id}/members", headers=viewer_h)
    assert member_list.status_code == 200
    assert len(member_list.json()) == 3

    # viewer 写入全部 403
    viewer_upload = await _upload(agent_client, tokens["viewer"], ws_id, "v.txt", b"x")
    assert viewer_upload.status_code == 403
    assert viewer_upload.json()["detail"]["code"] == "workspace_forbidden"
    viewer_delete = await agent_client.delete(
        f"/api/workspaces/{ws_id}/files", params={"path": "doc.txt"}, headers=viewer_h
    )
    assert viewer_delete.status_code == 403
    viewer_precreate = await agent_client.post(
        "/api/agents/chat/chat/sessions", json={"workspace_id": ws_id}, headers=viewer_h
    )
    assert viewer_precreate.status_code == 403
    viewer_chat = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "不应写入", "workspace_id": ws_id},
        headers=viewer_h,
    )
    assert viewer_chat.status_code == 403
    viewer_chat_existing = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "不应写入", "session_id": owner_session},
        headers=viewer_h,
    )
    assert viewer_chat_existing.status_code == 403
    viewer_stream = await agent_client.post(
        "/api/agents/chat/chat/stream",
        json={"message": "不应写入", "session_id": owner_session},
        headers=viewer_h,
    )
    assert viewer_stream.status_code == 403
    viewer_title = await agent_client.patch(
        f"/api/agents/chat/chat/{owner_session}/title", json={"title": "x"}, headers=viewer_h
    )
    assert viewer_title.status_code == 403
    viewer_rename = await agent_client.patch(
        f"/api/workspaces/{ws_id}", json={"name": "x"}, headers=viewer_h
    )
    assert viewer_rename.status_code == 403
    viewer_delete_ws = await agent_client.request(
        "DELETE",
        f"/api/workspaces/{ws_id}",
        json={"confirm_name": "协作项目"},
        headers=viewer_h,
    )
    assert viewer_delete_ws.status_code == 403
    viewer_cancel = await agent_client.post(
        f"/api/agents/chat/chat/{owner_session}/cancel", headers=viewer_h
    )
    assert viewer_cancel.status_code == 403

    # editor 可上传、聊天、改名、删除文件；不能重命名/删除工作区或管理成员
    editor_upload = await _upload(agent_client, tokens["editor"], ws_id, "editor.txt", b"e")
    assert editor_upload.status_code == 200, editor_upload.text
    owner_files = await agent_client.get(f"/api/workspaces/{ws_id}/files", headers=owner_h)
    assert {entry["name"] for entry in owner_files.json()["entries"]} >= {
        "doc.txt",
        "editor.txt",
    }
    precreated = await agent_client.post(
        "/api/agents/chat/chat/sessions", json={"workspace_id": ws_id}, headers=editor_h
    )
    assert precreated.status_code == 200, precreated.text
    assert precreated.json()["workspace_id"] == ws_id
    editor_chat = await _create_session(
        agent_client, agent_gateway, tokens["editor"], "editor in shared", workspace_id=ws_id
    )
    owner_sessions = await agent_client.get(f"/api/workspaces/{ws_id}/sessions", headers=owner_h)
    assert any(row["session_id"] == editor_chat["session_id"] for row in owner_sessions.json())
    agent_gateway.script.append(("re:继续 owner 会话", []))
    editor_continue = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "继续 owner 会话", "session_id": owner_session},
        headers=editor_h,
    )
    assert editor_continue.status_code == 200, editor_continue.text
    # editor 也可以继续自己创建的会话
    gateway = agent_gateway
    gateway.script.append(("re:继续 editor 会话", []))
    editor_continue_own = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "继续 editor 会话", "session_id": editor_chat["session_id"]},
        headers=editor_h,
    )
    assert editor_continue_own.status_code == 200, editor_continue_own.text
    editor_rename_session = await agent_client.patch(
        f"/api/agents/chat/chat/{owner_session}/title",
        json={"title": "协作标题"},
        headers=editor_h,
    )
    assert editor_rename_session.status_code == 200, editor_rename_session.text
    editor_delete_file = await agent_client.delete(
        f"/api/workspaces/{ws_id}/files", params={"path": "editor.txt"}, headers=editor_h
    )
    assert editor_delete_file.status_code == 200, editor_delete_file.text
    editor_rename_ws = await agent_client.patch(
        f"/api/workspaces/{ws_id}", json={"name": "x"}, headers=editor_h
    )
    assert editor_rename_ws.status_code == 403
    editor_delete_ws = await agent_client.request(
        "DELETE",
        f"/api/workspaces/{ws_id}",
        json={"confirm_name": "协作项目"},
        headers=editor_h,
    )
    assert editor_delete_ws.status_code == 403
    editor_manage = await _add_member(agent_client, tokens["editor"], ws_id, ids["outsider"])
    assert editor_manage.status_code == 403

    # viewer 仍能读取 editor 创建的会话
    assert (
        await agent_client.get(
            f"/api/agents/chat/chat/{editor_chat['session_id']}", headers=viewer_h
        )
    ).status_code == 200

    # editor 可将共享工作区中的会话移动到自己拥有的工作区
    editor_ws_list = await agent_client.get("/api/workspaces", headers=editor_h)
    editor_default = next(item for item in editor_ws_list.json() if item["is_default"])
    moved = await agent_client.patch(
        f"/api/agents/chat/chat/{editor_chat['session_id']}/workspace",
        json={"workspace_id": editor_default["id"]},
        headers=editor_h,
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["workspace_id"] == editor_default["id"]

    # 非成员不能读取/写入共享工作区与会话
    for method, path, kwargs in (
        ("get", f"/api/workspaces/{ws_id}/sessions", {}),
        ("get", f"/api/workspaces/{ws_id}/files", {}),
        ("get", f"/api/workspaces/{ws_id}/members", {}),
        ("get", f"/api/agents/chat/chat/{owner_session}", {}),
        ("get", f"/api/agents/chat/chat/{owner_session}/messages", {}),
        ("patch", f"/api/agents/chat/chat/{owner_session}/title", {"json": {"title": "x"}}),
    ):
        response = await getattr(agent_client, method)(path, headers=outsider_h, **kwargs)
        assert response.status_code == 404, (path, response.status_code)
    outsider_chat = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "x", "workspace_id": ws_id},
        headers=outsider_h,
    )
    assert outsider_chat.status_code == 404
    assert outsider_chat.json()["detail"]["code"] == "workspace_not_found"
    outsider_existing = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "x", "session_id": owner_session},
        headers=outsider_h,
    )
    assert outsider_existing.status_code == 404

    # owner 移除 viewer 后其立即失去全部访问
    removed = await agent_client.delete(
        f"/api/workspaces/{ws_id}/members/{ids['viewer']}", headers=owner_h
    )
    assert removed.status_code == 200, removed.text
    assert removed.json() == {"deleted": ids["viewer"]}
    for path in (
        f"/api/workspaces/{ws_id}/sessions",
        f"/api/workspaces/{ws_id}/files",
        f"/api/workspaces/{ws_id}/members",
    ):
        assert (await agent_client.get(path, headers=viewer_h)).status_code == 404
    viewer_ws = await agent_client.get("/api/workspaces", headers=viewer_h)
    assert all(row["id"] != ws_id for row in viewer_ws.json())
    # 重复移除 404；移除 owner 400
    again = await agent_client.delete(
        f"/api/workspaces/{ws_id}/members/{ids['viewer']}", headers=owner_h
    )
    assert again.status_code == 404
    remove_owner = await agent_client.delete(
        f"/api/workspaces/{ws_id}/members/{ids['owner']}", headers=owner_h
    )
    assert remove_owner.status_code == 400

    # 管理员可管理任意工作区成员；但不因此获得文件/会话隐式访问
    admin_list = await agent_client.get(f"/api/workspaces/{ws_id}/members", headers=admin_h)
    assert admin_list.status_code == 200
    admin_add = await _add_member(agent_client, tokens["admin"], ws_id, ids["outsider"], "viewer")
    assert admin_add.status_code == 200, admin_add.text
    assert (
        await agent_client.get(f"/api/workspaces/{ws_id}/members", headers=outsider_h)
    ).status_code == 200
    admin_remove = await agent_client.request(
        "DELETE",
        f"/api/workspaces/{ws_id}/members",
        json={"user_id": ids["outsider"]},
        headers=admin_h,
    )
    assert admin_remove.status_code == 200
    assert admin_remove.json() == {"deleted": ids["outsider"]}
    assert (
        await agent_client.get(f"/api/workspaces/{ws_id}/members", headers=outsider_h)
    ).status_code == 404
    assert (
        await agent_client.get(f"/api/workspaces/{ws_id}/files", headers=admin_h)
    ).status_code == 404


# ---------------------------------------------------------------------------
# 2. 服务 API Key
# ---------------------------------------------------------------------------


async def test_api_key_lifecycle_auth_scopes_and_revocation(
    client, agent_client, agent_gateway, agent_db
):
    tokens, ids = await _accounts(client, "admin", "alice", "bob")
    alice_h = auth(tokens["alice"])
    bob_h = auth(tokens["bob"])

    created = await agent_client.post(
        "/api/api-keys",
        json={"name": "ci-script", "scopes": ["workspaces", "usage"]},
        headers=alice_h,
    )
    assert created.status_code == 200, created.text
    payload = created.json()
    raw_key = payload["key"]
    key_id = payload["id"]
    assert raw_key.startswith("ak_") and len(raw_key) > 20
    assert payload["prefix"] == raw_key[:8]
    assert payload["scopes"] == ["workspaces", "usage"]
    assert payload["last_used_at"] is None
    assert payload["revoked_at"] is None

    # 库里只存 SHA-256 哈希，不存明文
    row = await agent_db.get(ApiKey, key_id)
    assert row is not None
    assert row.key_hash == hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
    stored_text = " ".join(
        [row.name, row.prefix, row.username, row.role, row.key_hash, json.dumps(row.scopes)]
    )
    assert raw_key not in stored_text

    # 列表脱敏：只含 prefix，不含明文或哈希
    listed = await agent_client.get("/api/api-keys", headers=alice_h)
    assert listed.status_code == 200, listed.text
    items = listed.json()
    assert len(items) == 1
    assert items[0]["prefix"] == raw_key[:8]
    assert "key" not in items[0] and "key_hash" not in items[0]
    assert raw_key not in json.dumps(items)

    # X-API-Key 与 Authorization: Bearer ak_ 两种方式均可认证
    usage = await agent_client.get("/api/usage/me", headers={"X-API-Key": raw_key})
    assert usage.status_code == 200, usage.text
    assert usage.json()["user_id"] == ids["alice"]
    ws = await agent_client.get("/api/workspaces", headers={"Authorization": f"Bearer {raw_key}"})
    assert ws.status_code == 200, ws.text

    # last_used_at 在成功使用后更新
    listed = await agent_client.get("/api/api-keys", headers=alice_h)
    assert listed.json()[0]["last_used_at"] is not None

    # 作用域：未授予 chat -> 403 insufficient_scope
    denied_scope = await agent_client.get("/api/agents", headers={"X-API-Key": raw_key})
    assert denied_scope.status_code == 403
    assert denied_scope.json()["detail"]["code"] == "insufficient_scope"

    # chat 作用域 key 可读会话消息，但读用量/工作区被拒
    chat_created = await agent_client.post(
        "/api/api-keys", json={"name": "chat-key", "scopes": ["chat"]}, headers=alice_h
    )
    assert chat_created.status_code == 200
    chat_key = chat_created.json()["key"]
    # 用 JWT 建一个会话（默认工作区）
    session = await _create_session(agent_client, agent_gateway, tokens["alice"], "api key test")
    sid = session["session_id"]
    messages = await agent_client.get(
        f"/api/agents/chat/chat/{sid}/messages",
        headers={"Authorization": f"Bearer {chat_key}"},
    )
    assert messages.status_code == 200, messages.text
    for path in ("/api/usage/me", "/api/workspaces"):
        denied = await agent_client.get(path, headers={"X-API-Key": chat_key})
        assert denied.status_code == 403
        assert denied.json()["detail"]["code"] == "insufficient_scope"

    # 缺省作用域为 ["*"]
    wildcard = await agent_client.post(
        "/api/api-keys", json={"name": "default-key"}, headers=alice_h
    )
    assert wildcard.status_code == 200
    assert wildcard.json()["scopes"] == ["*"]
    wildcard_key = wildcard.json()["key"]

    # 非通配作用域访问未归类路径先被作用域拦截
    scope_denied = await agent_client.get("/api/api-keys", headers={"X-API-Key": raw_key})
    assert scope_denied.status_code == 403
    assert scope_denied.json()["detail"]["code"] == "insufficient_scope"

    # API Key 不能管理 API Key（即使拥有 "*" 也必须用登录令牌）
    for method, path, body in (
        ("get", "/api/api-keys", None),
        ("post", "/api/api-keys", {"name": "escalate"}),
        ("delete", f"/api/api-keys/{key_id}", None),
    ):
        kwargs = {"json": body} if body is not None else {}
        denied = await getattr(agent_client, method)(
            path, headers={"X-API-Key": wildcard_key}, **kwargs
        )
        assert denied.status_code == 403, (path, denied.status_code)
        assert denied.json()["detail"]["code"] == "api_key_forbidden"

    # 参数校验
    for body in (
        {"name": "   "},
        {"name": "x" * 101},
        {"name": "x", "scopes": []},
        {"name": "x", "scopes": ["unknown"]},
        {"name": "x", "scopes": "workspaces"},
    ):
        bad = await agent_client.post("/api/api-keys", json=body, headers=alice_h)
        assert bad.status_code in (400, 422), (body, bad.status_code)
    assert (
        await agent_client.post("/api/api-keys", json={"name": "x", "scopes": [1]}, headers=alice_h)
    ).status_code in (400, 422)

    # 无效/已撤销 token 一律 401；其他用户不能撤销
    for headers in (
        {"X-API-Key": "ak_invalid"},
        {"Authorization": "Bearer ak_invalid"},
    ):
        assert (await agent_client.get("/api/usage/me", headers=headers)).status_code == 401
    assert (await agent_client.delete(f"/api/api-keys/{key_id}", headers=bob_h)).status_code == 404
    assert (await agent_client.delete("/api/api-keys/999999", headers=alice_h)).status_code == 404

    # 管理员可撤销任意用户的 API Key（审计记录操作者与 owner）
    admin_target = await agent_client.post(
        "/api/api-keys", json={"name": "admin-revoke-target"}, headers=alice_h
    )
    assert admin_target.status_code == 200
    admin_revoked = await agent_client.delete(
        f"/api/api-keys/{admin_target.json()['id']}", headers=auth(tokens["admin"])
    )
    assert admin_revoked.status_code == 200, admin_revoked.text
    assert (
        await agent_client.get("/api/usage/me", headers={"X-API-Key": admin_target.json()["key"]})
    ).status_code == 401

    revoked = await agent_client.delete(f"/api/api-keys/{key_id}", headers=alice_h)
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked"] == key_id
    assert revoked.json()["revoked_at"] is not None
    for headers in (
        {"X-API-Key": raw_key},
        {"Authorization": f"Bearer {raw_key}"},
    ):
        assert (await agent_client.get("/api/usage/me", headers=headers)).status_code == 401
    active = await agent_client.get("/api/api-keys", headers=alice_h)
    assert all(item["id"] != key_id for item in active.json())
    history = await agent_client.get(
        "/api/api-keys", params={"include_revoked": "true"}, headers=alice_h
    )
    revoked_item = next(item for item in history.json() if item["id"] == key_id)
    assert revoked_item["revoked_at"] is not None


# ---------------------------------------------------------------------------
# 3. 审计日志
# ---------------------------------------------------------------------------


async def test_agent_audit_logging_and_admin_list(client, agent_client):
    tokens, ids = await _accounts(client, "admin", "alice")
    admin_h = auth(tokens["admin"])
    alice_h = auth(tokens["alice"])

    global_quota = await agent_client.put(
        "/api/admin/quotas/global",
        json={"period": "daily", "token_limit": 1000, "cost_limit_usd": 1.5},
        headers=admin_h,
    )
    assert global_quota.status_code == 200, global_quota.text
    user_quota = await agent_client.put(
        f"/api/admin/quotas/users/{ids['alice']}",
        json={"period": "monthly", "token_limit": 5000},
        headers=admin_h,
    )
    assert user_quota.status_code == 200, user_quota.text
    price = await agent_client.put(
        "/api/admin/prices",
        json={
            "provider": "deepseek",
            "model": "deepseek-chat",
            "input_per_1m": 0.5,
            "output_per_1m": 1.0,
        },
        headers=admin_h,
    )
    assert price.status_code == 200, price.text

    # API Key 创建/撤销事件
    key_response = await agent_client.post(
        "/api/api-keys", json={"name": "audited-key", "scopes": ["usage"]}, headers=alice_h
    )
    assert key_response.status_code == 200
    key_id = key_response.json()["id"]
    key_plaintext = key_response.json()["key"]
    assert (
        await agent_client.delete(f"/api/api-keys/{key_id}", headers=alice_h)
    ).status_code == 200

    # 工作区成员增删事件
    workspace = await _create_workspace(agent_client, tokens["alice"], "审计协作")
    ws_id = workspace["id"]
    assert (
        await _add_member(agent_client, tokens["alice"], ws_id, ids["admin"], "viewer")
    ).status_code == 200
    assert (
        await agent_client.delete(
            f"/api/workspaces/{ws_id}/members/{ids['admin']}", headers=alice_h
        )
    ).status_code == 200

    logs_response = await agent_client.get("/api/admin/audit-logs", headers=admin_h)
    assert logs_response.status_code == 200, logs_response.text
    body = logs_response.json()
    logs = body["logs"]
    actions = [item["action"] for item in logs]
    assert body["total"] >= 7
    for expected in (
        "quota.updated",
        "price.updated",
        "api_key.created",
        "api_key.revoked",
        "workspace.member_added",
        "workspace.member_removed",
    ):
        assert expected in actions, expected
    # 默认按时间倒序（同一毫秒内按自增 id 倒序）
    ids_order = [item["id"] for item in logs]
    assert ids_order == sorted(ids_order, reverse=True)
    assert all(item["actor_type"] == "user" for item in logs)
    assert key_plaintext not in json.dumps(body, ensure_ascii=False)
    key_events = [item for item in logs if item["action"] == "api_key.created"]
    assert key_events[0]["resource_type"] == "api_key"
    assert key_events[0]["resource_id"] == str(key_id)
    assert key_events[0]["detail"] == {
        "name": "audited-key",
        "prefix": key_plaintext[:8],
        "scopes": ["usage"],
    }

    # 过滤条件
    by_action = await agent_client.get(
        "/api/admin/audit-logs", params={"action": "price.updated"}, headers=admin_h
    )
    assert by_action.status_code == 200
    assert [item["action"] for item in by_action.json()["logs"]] == ["price.updated"]
    assert by_action.json()["total"] == 1
    assert by_action.json()["logs"][0]["resource_id"] == "deepseek:deepseek-chat"

    by_resource = await agent_client.get(
        "/api/admin/audit-logs", params={"resource_type": "api_key"}, headers=admin_h
    )
    assert {item["action"] for item in by_resource.json()["logs"]} == {
        "api_key.created",
        "api_key.revoked",
    }
    by_user = await agent_client.get(
        "/api/admin/audit-logs", params={"user_id": ids["alice"]}, headers=admin_h
    )
    alice_logs = by_user.json()["logs"]
    assert alice_logs and all(item["user_id"] == ids["alice"] for item in alice_logs)
    assert {item["action"] for item in alice_logs} >= {"api_key.created", "workspace.member_added"}
    by_workspace = await agent_client.get(
        "/api/admin/audit-logs",
        params={"resource_type": "workspace", "resource_id": ws_id},
        headers=admin_h,
    )
    assert by_workspace.json()["total"] == 2
    by_actor = await agent_client.get(
        "/api/admin/audit-logs", params={"actor_type": "system"}, headers=admin_h
    )
    assert by_actor.json()["total"] == 0
    future = await agent_client.get(
        "/api/admin/audit-logs", params={"from": "2099-01-01T00:00:00Z"}, headers=admin_h
    )
    assert future.status_code == 200 and future.json()["total"] == 0
    invalid_time = await agent_client.get(
        "/api/admin/audit-logs", params={"from": "not-a-time"}, headers=admin_h
    )
    assert invalid_time.status_code == 400
    inverted = await agent_client.get(
        "/api/admin/audit-logs",
        params={"from": "2026-01-02T00:00:00Z", "to": "2026-01-01T00:00:00Z"},
        headers=admin_h,
    )
    assert inverted.status_code == 400
    paged = await agent_client.get(
        "/api/admin/audit-logs", params={"limit": 2, "offset": 1}, headers=admin_h
    )
    assert paged.status_code == 200
    assert len(paged.json()["logs"]) == 2
    assert paged.json()["total"] == body["total"]

    # 非管理员 403
    denied = await agent_client.get("/api/admin/audit-logs", headers=alice_h)
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "forbidden"


# ---------------------------------------------------------------------------
# 4. Hub Server：模型密钥轮换、脱敏与审计
# ---------------------------------------------------------------------------


async def test_hub_model_key_rotation_masking_and_audit(client):
    tokens, ids = await _accounts(client, "admin", "bob")
    admin_h = auth(tokens["admin"])
    bob_h = auth(tokens["bob"])

    saved = await client.post(
        "/api/admin/model-config",
        json={
            "provider": "deepseek",
            "api_key": "sk-primary-123456",
            "secondary_api_key": "sk-secondary-123456",
            "model": "deepseek-chat",
            "context_window": 65536,
        },
        headers=admin_h,
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["configured"] is True
    assert body["api_key_masked"].startswith("sk-p") and body["api_key_masked"].endswith("****")
    assert body["api_key_secondary_masked"].startswith("sk-s")
    assert body["has_secondary_key"] is True
    assert body["active_key_source"] == "primary"
    serialized = json.dumps(body)
    assert "sk-primary-123456" not in serialized
    assert "sk-secondary-123456" not in serialized

    fetched = await client.get("/api/admin/model-config", headers=admin_h)
    assert fetched.status_code == 200
    assert fetched.json()["api_key_secondary_masked"].startswith("sk-s")
    assert "sk-secondary-123456" not in json.dumps(fetched.json())

    # 运行期仍使用主密钥
    current = await client.get("/api/model-config/current", headers=admin_h)
    assert current.status_code == 200
    assert current.json()["api_key"] == "sk-primary-123456"

    # 提升备用密钥为主密钥（无需请求体）
    promoted = await client.post("/api/admin/model-config/rotate-key", headers=admin_h)
    assert promoted.status_code == 200, promoted.text
    promoted_body = promoted.json()
    assert promoted_body["api_key_masked"].startswith("sk-s")
    assert promoted_body["api_key_secondary_masked"] == ""
    assert promoted_body["has_secondary_key"] is False
    assert promoted_body["active_key_source"] == "primary"
    assert "sk-secondary-123456" not in json.dumps(promoted_body)
    current = await client.get("/api/model-config/current", headers=admin_h)
    assert current.json()["api_key"] == "sk-secondary-123456"

    # 没有备用密钥也没有新密钥 -> 400
    missing = await client.post("/api/admin/model-config/rotate-key", json={}, headers=admin_h)
    assert missing.status_code == 400
    assert missing.json()["detail"]["code"] == "invalid_request"

    # 直接提供新密钥轮换
    rotated = await client.post(
        "/api/admin/model-config/rotate-key",
        json={"new_api_key": "sk-third-999999"},
        headers=admin_h,
    )
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["api_key_masked"].startswith("sk-t")
    assert rotated.json()["has_secondary_key"] is False
    assert "sk-third-999999" not in json.dumps(rotated.json())
    current = await client.get("/api/model-config/current", headers=admin_h)
    assert current.json()["api_key"] == "sk-third-999999"

    # 类型校验
    bad_new = await client.post(
        "/api/admin/model-config/rotate-key", json={"new_api_key": 123}, headers=admin_h
    )
    assert bad_new.status_code == 400
    bad_secondary = await client.post(
        "/api/admin/model-config",
        json={
            "provider": "deepseek",
            "model": "deepseek-chat",
            "secondary_api_key": 123,
        },
        headers=admin_h,
    )
    assert bad_secondary.status_code == 400

    # 只写 secondary_api_key 时保留主密钥并更新备用密钥
    staged = await client.post(
        "/api/admin/model-config",
        json={
            "provider": "deepseek",
            "model": "deepseek-chat",
            "secondary_api_key": "sk-keep-123456",
        },
        headers=admin_h,
    )
    assert staged.status_code == 200, staged.text
    assert staged.json()["has_secondary_key"] is True
    assert "sk-keep-123456" not in json.dumps(staged.json())
    current = await client.get("/api/model-config/current", headers=admin_h)
    assert current.json()["api_key"] == "sk-third-999999"

    # 用户管理变更写入审计；删除用户前记录
    bob_id = ids["bob"]
    role_changed = await client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "admin"}, headers=admin_h
    )
    assert role_changed.status_code == 200, role_changed.text
    deleted = await client.delete(f"/api/admin/users/{bob_id}", headers=admin_h)
    assert deleted.status_code == 200, deleted.text

    all_logs = await client.get("/api/admin/audit-logs", headers=admin_h)
    assert all_logs.status_code == 200, all_logs.text
    logs = all_logs.json()["logs"]
    actions = {item["action"] for item in logs}
    assert {
        "model_config.saved",
        "model_config.key_rotated",
        "user.role_changed",
        "user.deleted",
    } <= actions
    dumped_logs = json.dumps(all_logs.json(), ensure_ascii=False)
    for secret in (
        "sk-primary-123456",
        "sk-secondary-123456",
        "sk-third-999999",
        "sk-keep-123456",
    ):
        assert secret not in dumped_logs

    rotated_logs = await client.get(
        "/api/admin/audit-logs",
        params={"action": "model_config.key_rotated"},
        headers=admin_h,
    )
    assert rotated_logs.status_code == 200
    methods = {item["detail"]["method"] for item in rotated_logs.json()["logs"]}
    assert methods == {"promote_secondary", "new_key"}
    user_logs = await client.get(
        "/api/admin/audit-logs",
        params={"resource_type": "user", "resource_id": str(bob_id)},
        headers=admin_h,
    )
    assert user_logs.status_code == 200
    assert {item["action"] for item in user_logs.json()["logs"]} == {
        "user.role_changed",
        "user.deleted",
    }
    by_user = await client.get(
        "/api/admin/audit-logs",
        params={"user_id": ids["admin"], "actor_type": "user"},
        headers=admin_h,
    )
    assert by_user.status_code == 200
    assert by_user.json()["total"] == all_logs.json()["total"]

    # 审计接口校验与权限
    assert (
        await client.get("/api/admin/audit-logs", headers=bob_h)
    ).status_code == 401  # bob 已被删除，令牌失效
    assert (
        await client.get("/api/admin/audit-logs", params={"from": "bad"}, headers=admin_h)
    ).status_code == 400
    assert (
        await client.get(
            "/api/admin/audit-logs",
            params={"from": "2026-01-02T00:00:00Z", "to": "2026-01-01T00:00:00Z"},
            headers=admin_h,
        )
    ).status_code == 400

    # 非管理员（重新注册一个普通用户）403
    await register(client, "carol")
    carol = await login(client, "carol")
    denied = await client.get("/api/admin/audit-logs", headers=auth(carol["access_token"]))
    assert denied.status_code == 403


async def test_hub_resolve_effective_falls_back_to_secondary_on_primary_failure(
    client, app, monkeypatch
):
    """主密钥无法解密时运行期降级使用备用密钥。"""
    from hub_server.model_config import _fernet, resolve_effective
    from hub_server.models import ModelConfig
    from sqlalchemy import select

    await register(client, "solo-admin")
    async with app.state.sessionmaker() as session:
        row = ModelConfig(
            base_url="https://api.deepseek.com",
            provider="deepseek",
            model="deepseek-chat",
            api_key_cipher="not-a-valid-cipher",
            api_key_secondary_cipher=_fernet().encrypt(b"sk-fallback-key").decode("ascii"),
        )
        session.add(row)
        await session.commit()
        effective = await resolve_effective(session)
        stored = await session.scalar(select(ModelConfig))
        assert stored is not None
    assert effective["source"] == "db"
    assert effective["api_key"] == "sk-fallback-key"


# ---------------------------------------------------------------------------
# 5. 迁移往返
# ---------------------------------------------------------------------------


def _sync_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _connect(url: str) -> psycopg.Connection:
    return psycopg.connect(_sync_url(url), autocommit=True)


def _alembic_downgrade(url: str, ini_path: str, revision: str) -> None:
    cfg = Config(ini_path)
    cfg.attributes["url"] = url
    command.downgrade(cfg, revision)


def test_agent_runtime_governance_migration_roundtrip(empty_database_url):
    url = empty_database_url
    alembic_upgrade(url, AGENT_INI, AGENT_PREVIOUS_REVISION)
    with _connect(url) as conn:
        for table in ("workspace_members", "api_keys", "audit_logs"):
            assert conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone() == (
                None,
            )
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            AGENT_PREVIOUS_REVISION,
        )

    alembic_upgrade(url, AGENT_INI, AGENT_GOVERNANCE_REVISION)
    with _connect(url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            AGENT_GOVERNANCE_REVISION,
        )
        for table in ("workspace_members", "api_keys", "audit_logs"):
            assert conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone() == (
                table,
            )
        member_unique = conn.execute(
            "SELECT indexdef FROM pg_indexes "
            "WHERE tablename = 'workspace_members' "
            "AND indexname = 'uq_workspace_members_workspace_user'"
        ).fetchone()
        assert member_unique is not None and "UNIQUE" in member_unique[0]
        fk_action = conn.execute(
            "SELECT confdeltype FROM pg_constraint "
            "WHERE conname = 'workspace_members_workspace_id_fkey'"
        ).fetchone()
        assert fk_action == ("c",)
        key_hash_unique = conn.execute(
            "SELECT indexdef FROM pg_indexes "
            "WHERE tablename = 'api_keys' AND indexname = 'uq_api_keys_key_hash'"
        ).fetchone()
        assert key_hash_unique is not None and "UNIQUE" in key_hash_unique[0]
        api_key_columns = {
            row[0]
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'api_keys'"
            ).fetchall()
        }
        assert api_key_columns == {
            "id",
            "user_id",
            "username",
            "role",
            "name",
            "key_hash",
            "prefix",
            "scopes",
            "created_at",
            "last_used_at",
            "revoked_at",
        }
        audit_columns = {
            row[0]
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'audit_logs'"
            ).fetchall()
        }
        assert audit_columns == {
            "id",
            "user_id",
            "actor_type",
            "action",
            "resource_type",
            "resource_id",
            "detail",
            "created_at",
        }
        for index_name in (
            "ix_audit_logs_created_at",
            "ix_audit_logs_user_id",
            "ix_workspace_members_user_id",
        ):
            assert conn.execute("SELECT to_regclass(%s)", (f"public.{index_name}",)).fetchone() == (
                index_name,
            )

    _alembic_downgrade(url, AGENT_INI, AGENT_PREVIOUS_REVISION)
    with _connect(url) as conn:
        for table in ("workspace_members", "api_keys", "audit_logs"):
            assert conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone() == (
                None,
            )
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            AGENT_PREVIOUS_REVISION,
        )
    alembic_upgrade(url, AGENT_INI, AGENT_GOVERNANCE_REVISION)
    with _connect(url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            AGENT_GOVERNANCE_REVISION,
        )


def test_hub_governance_migration_roundtrip(empty_database_url):
    url = empty_database_url
    alembic_upgrade(url, SERVER_INI, HUB_PREVIOUS_REVISION)
    with _connect(url) as conn:
        columns = {
            row[0]
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'model_configs'"
            ).fetchall()
        }
        assert "api_key_secondary_cipher" not in columns
        assert conn.execute("SELECT to_regclass('public.audit_logs')").fetchone() == (None,)
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            HUB_PREVIOUS_REVISION,
        )

    alembic_upgrade(url, SERVER_INI, "head")
    with _connect(url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            HUB_GOVERNANCE_REVISION,
        )
        nullable = conn.execute(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_name = 'model_configs' "
            "AND column_name = 'api_key_secondary_cipher'"
        ).fetchone()
        assert nullable == ("YES",)
        assert conn.execute("SELECT to_regclass('public.audit_logs')").fetchone() == ("audit_logs",)
        for index_name in ("ix_audit_logs_created_at", "ix_audit_logs_user_id"):
            assert conn.execute("SELECT to_regclass(%s)", (f"public.{index_name}",)).fetchone() == (
                index_name,
            )

    _alembic_downgrade(url, SERVER_INI, HUB_PREVIOUS_REVISION)
    with _connect(url) as conn:
        columns = {
            row[0]
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'model_configs'"
            ).fetchall()
        }
        assert "api_key_secondary_cipher" not in columns
        assert conn.execute("SELECT to_regclass('public.audit_logs')").fetchone() == (None,)
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            HUB_PREVIOUS_REVISION,
        )
    alembic_upgrade(url, SERVER_INI, "head")
    with _connect(url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            HUB_GOVERNANCE_REVISION,
        )
