"""粘贴附件后端：预创建会话、pasted/ 会话隔离、移动复制与清理。

用例走真实 FastAPI 应用 + Hub Server 鉴权；数据库按用例迁移到 head，工作区
根目录与 LangGraph 状态都隔离。``chat`` 与 ``resume`` 两个 agent 共享同一套
预创建与 file_refs 校验逻辑，这里分别覆盖。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import uuid
from pathlib import Path

import pytest
from agent_runtime.framework.llm import FakeGateway
from agent_runtime.history import append_message, create_session
from agent_runtime.models import ChatSession
from agent_runtime.workspaces.errors import WorkspacePathInvalid
from agent_runtime.workspaces.service import ensure_default_workspace

from scripts.cleanup_agent_data import cleanup_workspaces, purge_empty_sessions
from tests.conftest import login, register


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway):
    """隔离工作区根目录的 agent app；LangGraph 用内存实现。"""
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


@pytest.fixture
async def token(client):
    await register(client, "pasteuser")
    return (await login(client, "pasteuser"))["access_token"]


@pytest.fixture
async def token_b(client):
    await register(client, "pasteother")
    return (await login(client, "pasteother"))["access_token"]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _create(client, token: str, name: str) -> dict:
    response = await client.post("/api/workspaces", json={"name": name}, headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def _default(client, token: str) -> dict:
    response = await client.get("/api/workspaces", headers=auth(token))
    assert response.status_code == 200, response.text
    return next(item for item in response.json() if item["is_default"])


async def _precreate(client, token: str, agent: str = "chat", body: dict | None = None):
    return await client.post(
        f"/api/agents/{agent}/chat/sessions",
        json=body if body is not None else None,
        headers=auth(token),
    )


async def _upload(
    client,
    token: str,
    workspace_id: str,
    path: str,
    name: str,
    content: bytes,
    *,
    session_id: str | None = None,
):
    params = {"path": path}
    if session_id is not None:
        params["session_id"] = session_id
    return await client.post(
        f"/api/workspaces/{workspace_id}/files",
        params=params,
        files={"files": (name, content, "text/plain")},
        headers=auth(token),
    )


async def _list(
    client, token: str, workspace_id: str, *, path: str = "", session_id: str | None = None
):
    params: dict[str, str] = {"path": path}
    if session_id is not None:
        params["session_id"] = session_id
    return await client.get(
        f"/api/workspaces/{workspace_id}/files", params=params, headers=auth(token)
    )


async def _download(
    client, token: str, workspace_id: str, path: str, *, session_id: str | None = None
):
    params: dict[str, str] = {"path": path}
    if session_id is not None:
        params["session_id"] = session_id
    return await client.get(
        f"/api/workspaces/{workspace_id}/files/content", params=params, headers=auth(token)
    )


async def _delete(
    client,
    token: str,
    workspace_id: str,
    path: str,
    *,
    session_id: str | None = None,
    recursive: bool = False,
):
    params: dict[str, str] = {"path": path}
    if session_id is not None:
        params["session_id"] = session_id
    if recursive:
        params["recursive"] = "true"
    return await client.delete(
        f"/api/workspaces/{workspace_id}/files", params=params, headers=auth(token)
    )


async def _workspace_sessions(client, token: str, workspace_id: str) -> list[dict]:
    response = await client.get(f"/api/workspaces/{workspace_id}/sessions", headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# 3.1 预创建会话
# ---------------------------------------------------------------------------


async def test_precreate_session_default_and_specified_workspace(agent_client, token):
    preferred = await _create(agent_client, token, "预创建目标")

    response = await _precreate(agent_client, token)
    assert response.status_code == 200, response.text
    created = response.json()
    assert created["agent"] == "chat"
    assert created["workspace_id"] == (await _default(agent_client, token))["id"]

    # 空会话正常出现在会话列表，且没有消息/运行。
    sessions = await _workspace_sessions(agent_client, token, created["workspace_id"])
    assert created["session_id"] in {row["session_id"] for row in sessions}
    messages = await agent_client.get(
        f"/api/agents/chat/chat/{created['session_id']}/messages", headers=auth(token)
    )
    assert messages.status_code == 200, messages.text
    assert messages.json() == []

    specified = await _precreate(agent_client, token, body={"workspace_id": preferred["id"]})
    assert specified.status_code == 200, specified.text
    assert specified.json()["workspace_id"] == preferred["id"]

    # 空 body 与不传 body 等价。
    empty_body = await _precreate(agent_client, token, body={})
    assert empty_body.status_code == 200, empty_body.text


async def test_precreate_session_resume_agent(agent_client, token):
    workspace = await _create(agent_client, token, "简历预创建")

    response = await _precreate(
        agent_client, token, agent="resume", body={"workspace_id": workspace["id"]}
    )
    assert response.status_code == 200, response.text
    created = response.json()
    assert created["agent"] == "resume"
    assert created["workspace_id"] == workspace["id"]

    metadata = await agent_client.get(
        f"/api/agents/resume/chat/{created['session_id']}", headers=auth(token)
    )
    assert metadata.status_code == 200, metadata.text
    assert metadata.json()["workspace_id"] == workspace["id"]


async def test_precreate_session_rejects_unknown_agent_and_foreign_workspace(
    agent_client, token, token_b
):
    unknown = await _precreate(agent_client, token, agent="missing-agent")
    assert unknown.status_code == 404
    assert unknown.json()["detail"]["code"] == "not_found"

    foreign = await _create(agent_client, token_b, "别人的工作区")
    response = await _precreate(agent_client, token, body={"workspace_id": foreign["id"]})
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "workspace_not_found"


# ---------------------------------------------------------------------------
# 3.2 file_refs 的 pasted/<session_id>/ 前缀校验
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("agent", ["chat", "resume"])
async def test_file_refs_pasted_path_must_belong_to_current_session(
    agent_client, agent_gateway, token, agent
):
    workspace = await _create(agent_client, token, f"{agent} 附件区")
    session_a = (
        await _precreate(agent_client, token, agent=agent, body={"workspace_id": workspace["id"]})
    ).json()["session_id"]
    session_b = (
        await _precreate(agent_client, token, agent=agent, body={"workspace_id": workspace["id"]})
    ).json()["session_id"]
    pasted_path = f"pasted/{session_a}/粘贴的 Markdown (1).md"

    upload = await _upload(
        agent_client,
        token,
        workspace["id"],
        f"pasted/{session_a}",
        "粘贴的 Markdown (1).md",
        b"session-secret",
        session_id=session_a,
    )
    assert upload.status_code == 200, upload.text

    # 当前会话：允许，并把文件内容注入本轮模型上下文。
    agent_gateway.add(f"re:current-{agent}")
    allowed = await agent_client.post(
        f"/api/agents/{agent}/chat",
        json={"message": "current", "session_id": session_a, "file_refs": [pasted_path]},
        headers=auth(token),
    )
    assert allowed.status_code == 200, allowed.text
    assert "session-secret" in json.dumps(agent_gateway.seen[-1]["messages"], ensure_ascii=False)

    # 其他会话：400 invalid_file_ref，且不创建消息或运行。
    blocked = await agent_client.post(
        f"/api/agents/{agent}/chat",
        json={"message": "other", "session_id": session_b, "file_refs": [pasted_path]},
        headers=auth(token),
    )
    assert blocked.status_code == 400, blocked.text
    assert blocked.json()["detail"]["code"] == "invalid_file_ref"
    messages_b = await agent_client.get(
        f"/api/agents/{agent}/chat/{session_b}/messages", headers=auth(token)
    )
    assert messages_b.json() == []

    # 普通工作区文件不受 pasted/ 前缀限制。
    normal = await _upload(
        agent_client, token, workspace["id"], "", "normal.txt", b"normal-content"
    )
    assert normal.status_code == 200, normal.text
    agent_gateway.add(f"re:normal-{agent}")
    ordinary = await agent_client.post(
        f"/api/agents/{agent}/chat",
        json={"message": "normal", "session_id": session_b, "file_refs": ["normal.txt"]},
        headers=auth(token),
    )
    assert ordinary.status_code == 200, ordinary.text
    assert "normal-content" in json.dumps(agent_gateway.seen[-1]["messages"], ensure_ascii=False)


# ---------------------------------------------------------------------------
# 3.3 工作区文件 API 的会话校验
# ---------------------------------------------------------------------------


async def test_workspace_file_api_pasted_scope(agent_client, token):
    workspace = await _create(agent_client, token, "附件文件 API")
    other_workspace = await _create(agent_client, token, "另一个文件 API")
    session_a = (
        await _precreate(agent_client, token, body={"workspace_id": workspace["id"]})
    ).json()["session_id"]
    session_b = (
        await _precreate(agent_client, token, body={"workspace_id": workspace["id"]})
    ).json()["session_id"]
    foreign_session = (
        await _precreate(agent_client, token, body={"workspace_id": other_workspace["id"]})
    ).json()["session_id"]

    uploaded = await _upload(
        agent_client,
        token,
        workspace["id"],
        f"pasted/{session_a}",
        "note.md",
        b"note-body",
        session_id=session_a,
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["uploaded"][0]["path"] == f"pasted/{session_a}/note.md"

    # 上传前缀与会话不匹配、跨工作区、缺少 session_id 都被拒绝。
    for sid in (session_b, foreign_session, None):
        refused = await _upload(
            agent_client,
            token,
            workspace["id"],
            f"pasted/{session_a}",
            "other.md",
            b"x",
            session_id=sid,
        )
        assert refused.status_code == 404, refused.text

    # 普通根目录列表不暴露 pasted/。
    root = await _list(agent_client, token, workspace["id"])
    assert root.status_code == 200, root.text
    assert all(entry["name"] != "pasted" for entry in root.json()["entries"])

    # 携带当前会话 id 列举 pasted 根，只返回自己的附件。
    own = await _list(agent_client, token, workspace["id"], path="pasted", session_id=session_a)
    assert own.status_code == 200, own.text
    assert [entry["name"] for entry in own.json()["entries"]] == ["note.md"]
    assert own.json()["entries"][0]["path"] == f"pasted/{session_a}/note.md"

    # 其他会话请求同一目录/文件：404。
    other_list = await _list(
        agent_client, token, workspace["id"], path=f"pasted/{session_a}", session_id=session_b
    )
    assert other_list.status_code == 404
    no_session_list = await _list(agent_client, token, workspace["id"], path=f"pasted/{session_a}")
    assert no_session_list.status_code == 404

    # 下载：本会话成功，其他会话/无 session_id/其他工作区 404。
    own_download = await _download(
        agent_client,
        token,
        workspace["id"],
        f"pasted/{session_a}/note.md",
        session_id=session_a,
    )
    assert own_download.status_code == 200
    assert own_download.content == b"note-body"
    for sid, ws in (
        (session_b, workspace["id"]),
        (None, workspace["id"]),
        (foreign_session, other_workspace["id"]),
    ):
        denied = await _download(
            agent_client,
            token,
            ws,
            f"pasted/{session_a}/note.md",
            session_id=sid,
        )
        assert denied.status_code == 404, denied.text

    # 上传同会话已有文件：409，原内容不变。
    conflict = await _upload(
        agent_client,
        token,
        workspace["id"],
        f"pasted/{session_a}",
        "note.md",
        b"replaced",
        session_id=session_a,
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "file_exists"
    still_original = await _download(
        agent_client,
        token,
        workspace["id"],
        f"pasted/{session_a}/note.md",
        session_id=session_a,
    )
    assert still_original.content == b"note-body"

    # 删除：其他会话 404 且文件仍在；本会话成功。
    denied_delete = await _delete(
        agent_client,
        token,
        workspace["id"],
        f"pasted/{session_a}/note.md",
        session_id=session_b,
    )
    assert denied_delete.status_code == 404
    assert (
        await _download(
            agent_client,
            token,
            workspace["id"],
            f"pasted/{session_a}/note.md",
            session_id=session_a,
        )
    ).status_code == 200
    deleted = await _delete(
        agent_client,
        token,
        workspace["id"],
        f"pasted/{session_a}/note.md",
        session_id=session_a,
    )
    assert deleted.status_code == 200, deleted.text


async def test_draft_session_id_defers_session_creation(agent_client, agent_gateway, token):
    workspace = await _create(agent_client, token, "草稿会话")
    draft_id = str(uuid.uuid4())
    draft_path = f"pasted/{draft_id}/note.md"

    # 会话尚未创建：草稿目录可上传、可列举、可下载。
    uploaded = await _upload(
        agent_client,
        token,
        workspace["id"],
        f"pasted/{draft_id}",
        "note.md",
        b"draft-body",
        session_id=draft_id,
    )
    assert uploaded.status_code == 200, uploaded.text
    listed = await _list(
        agent_client,
        token,
        workspace["id"],
        path=f"pasted/{draft_id}",
        session_id=draft_id,
    )
    assert listed.status_code == 200, listed.text
    assert [entry["name"] for entry in listed.json()["entries"]] == ["note.md"]
    downloaded = await _download(
        agent_client,
        token,
        workspace["id"],
        draft_path,
        session_id=draft_id,
    )
    assert downloaded.status_code == 200, downloaded.text

    # 首次发送前没有会话，也不会留下空会话。
    sessions = await agent_client.get(
        f"/api/workspaces/{workspace['id']}/sessions", headers=auth(token)
    )
    assert sessions.status_code == 200, sessions.text
    assert sessions.json() == []

    # 首次发送带 draft_session_id：用该 id 建会话，file_refs 校验通过。
    agent_gateway.add("收到附件")
    response = await agent_client.post(
        "/api/agents/chat/chat",
        json={
            "message": "看下附件",
            "workspace_id": workspace["id"],
            "draft_session_id": draft_id,
            "file_refs": [draft_path],
        },
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    assert response.json()["session_id"] == draft_id
    meta = await agent_client.get(f"/api/agents/chat/chat/{draft_id}", headers=auth(token))
    assert meta.status_code == 200, meta.text

    # 非法草稿 id 被拒绝。
    bad = await agent_client.post(
        "/api/agents/chat/chat",
        json={
            "message": "x",
            "workspace_id": workspace["id"],
            "draft_session_id": "not-a-uuid",
        },
        headers=auth(token),
    )
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "invalid_session_id"


async def test_pasted_list_is_empty_before_first_upload(agent_client, token):
    workspace = await _create(agent_client, token, "空附件")
    session_id = (
        await _precreate(agent_client, token, body={"workspace_id": workspace["id"]})
    ).json()["session_id"]

    response = await _list(
        agent_client, token, workspace["id"], path="pasted", session_id=session_id
    )
    assert response.status_code == 200, response.text
    assert response.json()["entries"] == []


# ---------------------------------------------------------------------------
# 3.4 会话移动复制附件
# ---------------------------------------------------------------------------


async def test_session_move_copies_pasted_attachments(agent_client, token):
    source = await _create(agent_client, token, "移动源")
    target = await _create(agent_client, token, "移动目标")
    session_id = (
        await _precreate(agent_client, token, body={"workspace_id": source["id"]})
    ).json()["session_id"]
    upload = await _upload(
        agent_client,
        token,
        source["id"],
        f"pasted/{session_id}",
        "note.md",
        b"moved-body",
        session_id=session_id,
    )
    assert upload.status_code == 200, upload.text

    moved = await agent_client.patch(
        f"/api/agents/chat/chat/{session_id}/workspace",
        json={"workspace_id": target["id"]},
        headers=auth(token),
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["workspace_id"] == target["id"]

    copied = await _download(
        agent_client,
        token,
        target["id"],
        f"pasted/{session_id}/note.md",
        session_id=session_id,
    )
    assert copied.status_code == 200, copied.text
    assert copied.content == b"moved-body"

    # 会话已不属于源工作区，旧路径不再可读（文件即使残留也不可访问）。
    stale = await _download(
        agent_client,
        token,
        source["id"],
        f"pasted/{session_id}/note.md",
        session_id=session_id,
    )
    assert stale.status_code == 404


async def test_session_move_without_attachments_keeps_behavior(agent_client, token):
    source = await _create(agent_client, token, "无附件源")
    target = await _create(agent_client, token, "无附件目标")
    session_id = (
        await _precreate(agent_client, token, body={"workspace_id": source["id"]})
    ).json()["session_id"]

    moved = await agent_client.patch(
        f"/api/agents/chat/chat/{session_id}/workspace",
        json={"workspace_id": target["id"]},
        headers=auth(token),
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["workspace_id"] == target["id"]


async def test_session_move_copy_failure_rolls_back(agent_client, agent_app, token, monkeypatch):
    from agent_runtime import app as app_module

    source = await _create(agent_client, token, "失败源")
    target = await _create(agent_client, token, "失败目标")
    session_id = (
        await _precreate(agent_client, token, body={"workspace_id": source["id"]})
    ).json()["session_id"]
    upload = await _upload(
        agent_client,
        token,
        source["id"],
        f"pasted/{session_id}",
        "note.md",
        b"keep-me",
        session_id=session_id,
    )
    assert upload.status_code == 200, upload.text

    def _boom(*_args, **_kwargs):
        raise WorkspacePathInvalid("copy failed")

    monkeypatch.setattr(app_module, "copy_pasted_attachments", _boom)
    moved = await agent_client.patch(
        f"/api/agents/chat/chat/{session_id}/workspace",
        json={"workspace_id": target["id"]},
        headers=auth(token),
    )
    assert moved.status_code == 500, moved.text
    assert moved.json()["detail"]["code"] == "workspace_move_failed"

    # 会话仍归属原工作区，附件仍可读；目标工作区没有留下半迁移目录。
    metadata = await agent_client.get(f"/api/agents/chat/chat/{session_id}", headers=auth(token))
    assert metadata.json()["workspace_id"] == source["id"]
    assert (
        await _download(
            agent_client,
            token,
            source["id"],
            f"pasted/{session_id}/note.md",
            session_id=session_id,
        )
    ).status_code == 200
    root = Path(agent_app.state.settings.workspace_root)
    workspace_rows = await agent_client.get("/api/workspaces", headers=auth(token))
    user_id = next(row["user_id"] for row in workspace_rows.json() if row["id"] == target["id"])
    target_pasted = root / str(user_id) / "workspaces" / target["id"] / "pasted" / session_id
    assert not target_pasted.exists()


# ---------------------------------------------------------------------------
# 3.5 清理：空会话与孤儿 pasted/ 目录
# ---------------------------------------------------------------------------


def _age(path: Path, days: int = 10) -> None:
    old = (dt.datetime.now(dt.UTC) - dt.timedelta(days=days)).timestamp()
    os.utime(path, (old, old))


async def test_cleanup_removes_orphan_pasted_dirs(tmp_path):
    root = tmp_path / "wsroot"
    workspace_dir = root / "7" / "workspaces" / "w1"
    keep = workspace_dir / "pasted" / "session-keep"
    orphan = workspace_dir / "pasted" / "session-orphan"
    keep.mkdir(parents=True)
    orphan.mkdir(parents=True)
    (keep / "keep.md").write_text("keep")
    (orphan / "orphan.md").write_text("orphan")
    _age(orphan)

    report = cleanup_workspaces(
        root,
        dt.datetime.now(dt.UTC) - dt.timedelta(days=1),
        workspace_ids={(7, "w1")},
        session_ids={"session-keep"},
        session_workspaces={"session-keep": (7, "w1")},
    )

    assert keep.exists()
    assert not orphan.exists()
    assert report["pasted_removed"] == 1


async def test_purge_empty_sessions(agent_db):
    workspace = await ensure_default_workspace(7, agent_db)
    empty_id = await create_session(7, "chat", workspace.id, session=agent_db)
    used_id = await create_session(7, "chat", workspace.id, session=agent_db)
    await append_message(used_id, "user", "hello", session=agent_db)

    cutoff = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=5)
    removed = await purge_empty_sessions(agent_db, cutoff)

    assert removed == [empty_id]
    assert await agent_db.get(ChatSession, empty_id) is None
    assert await agent_db.get(ChatSession, used_id) is not None

    dry_removed = await purge_empty_sessions(agent_db, cutoff, dry_run=True)
    assert dry_removed == []
