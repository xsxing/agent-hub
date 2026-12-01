"""工作区管理：默认工作区、CRUD、会话归属、文件 API、删除级联与所有权。

这些用例走真实 FastAPI 应用 + 真 Hub Server 鉴权（``agent_client``），数据库
使用按用例迁移到 head 的独立库；工作区根目录使用 ``tmp_path`` 隔离。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from agent_runtime.extensions import build_engine
from agent_runtime.framework.llm import FakeGateway
from agent_runtime.models import ChatSession
from agent_runtime.workspaces.service import ensure_default_workspace
from asgi_lifespan import LifespanManager

from tests.asgi_utils import async_client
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
    await register(client, "wsuser")
    return (await login(client, "wsuser"))["access_token"]


@pytest.fixture
async def token_b(client):
    await register(client, "wsother")
    return (await login(client, "wsother"))["access_token"]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _workspaces(client, token) -> list[dict]:
    response = await client.get("/api/workspaces", headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def _default(client, token) -> dict:
    return next(item for item in await _workspaces(client, token) if item["is_default"])


async def _create(client, token, name: str) -> dict:
    response = await client.post("/api/workspaces", json={"name": name}, headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def _chat(client, gateway: FakeGateway, token: str, message: str, **extra) -> dict:
    gateway.script.append((f"re:{message}", []))
    response = await client.post(
        "/api/agents/chat/chat",
        json={"message": message, **extra},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# 默认工作区与 CRUD
# ---------------------------------------------------------------------------


async def test_default_workspace_lazily_created_once(agent_client, token):
    first = await _workspaces(agent_client, token)
    assert len(first) == 1
    default = first[0]
    assert default["is_default"] is True
    assert default["name"] == "默认工作区"
    assert default["session_count"] == 0
    assert default["file_count"] == 0
    assert default["bytes"] == 0

    second = await _workspaces(agent_client, token)
    assert [item["id"] for item in second] == [default["id"]]


async def test_ensure_default_workspace_is_race_safe(agent_database_url):
    engine, factory = build_engine(agent_database_url)
    try:
        barrier = asyncio.Barrier(2)

        async def attempt():
            async with factory() as session:
                await barrier.wait()
                row = await ensure_default_workspace(42, session)
                return row.id

        ids = await asyncio.gather(attempt(), attempt())
        assert ids[0] == ids[1]
        async with factory() as session:
            from agent_runtime.models import Workspace
            from sqlalchemy import func, select

            count = await session.scalar(
                select(func.count())
                .select_from(Workspace)
                .where(Workspace.user_id == 42, Workspace.is_default.is_(True))
            )
        assert count == 1
    finally:
        await engine.dispose()


async def test_create_list_rename_and_name_conflict(agent_client, token):
    alpha = await _create(agent_client, token, "Alpha")
    assert alpha["is_default"] is False

    conflict = await agent_client.post(
        "/api/workspaces", json={"name": "alpha"}, headers=auth(token)
    )
    assert conflict.status_code == 400
    assert conflict.json()["detail"]["code"] == "workspace_name_conflict"

    renamed = await agent_client.patch(
        f"/api/workspaces/{alpha['id']}", json={"name": "Beta"}, headers=auth(token)
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Beta"

    beta = await _create(agent_client, token, "Gamma")
    duplicate = await agent_client.patch(
        f"/api/workspaces/{beta['id']}", json={"name": "beta"}, headers=auth(token)
    )
    assert duplicate.status_code == 400
    assert duplicate.json()["detail"]["code"] == "workspace_name_conflict"

    # 默认工作区可以重命名（身份是 is_default，不是名称）
    default = await _default(agent_client, token)
    renamed_default = await agent_client.patch(
        f"/api/workspaces/{default['id']}",
        json={"name": "我的默认"},
        headers=auth(token),
    )
    assert renamed_default.status_code == 200
    assert renamed_default.json()["is_default"] is True


async def test_cross_user_and_unauthenticated_access(agent_client, token, token_b):
    workspace = await _create(agent_client, token, "私密")
    headers_b = auth(token_b)

    assert (await agent_client.get("/api/workspaces", headers=headers_b)).status_code == 200
    assert (
        await agent_client.patch(
            f"/api/workspaces/{workspace['id']}", json={"name": "x"}, headers=headers_b
        )
    ).status_code == 404
    assert (
        await agent_client.get(f"/api/workspaces/{workspace['id']}/sessions", headers=headers_b)
    ).status_code == 404
    assert (
        await agent_client.get(f"/api/workspaces/{workspace['id']}/files", headers=headers_b)
    ).status_code == 404
    assert (
        await agent_client.request(
            "DELETE",
            f"/api/workspaces/{workspace['id']}",
            json={"confirm_name": "私密"},
            headers=headers_b,
        )
    ).status_code == 404

    unauthenticated = await agent_client.get("/api/workspaces")
    assert unauthenticated.status_code == 401


# ---------------------------------------------------------------------------
# 会话归属
# ---------------------------------------------------------------------------


async def test_chat_resolves_default_and_specified_workspace(
    agent_client, agent_gateway, token, token_b
):
    default = await _default(agent_client, token)
    project = await _create(agent_client, token, "项目")

    by_default = await _chat(agent_client, agent_gateway, token, "默认会话")
    meta = await agent_client.get(
        f"/api/agents/chat/chat/{by_default['session_id']}", headers=auth(token)
    )
    assert meta.status_code == 200, meta.text
    assert meta.json()["workspace_id"] == default["id"]

    specified = await _chat(
        agent_client, agent_gateway, token, "项目会话", workspace_id=project["id"]
    )
    meta = await agent_client.get(
        f"/api/agents/chat/chat/{specified['session_id']}", headers=auth(token)
    )
    assert meta.json()["workspace_id"] == project["id"]

    # 已有会话必须与请求的工作区一致
    mismatch = await agent_client.post(
        "/api/agents/chat/chat",
        json={
            "session_id": specified["session_id"],
            "message": "再聊",
            "workspace_id": default["id"],
        },
        headers=auth(token),
    )
    assert mismatch.status_code == 400
    assert mismatch.json()["detail"]["code"] == "workspace_mismatch"

    # 指定他人的工作区：404，且不创建会话
    other_ws = await _create(agent_client, token_b, "他人的")
    foreign = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "偷看", "workspace_id": other_ws["id"]},
        headers=auth(token),
    )
    assert foreign.status_code == 404
    assert foreign.json()["detail"]["code"] == "workspace_not_found"

    # 缺少/未知工作区同样 404
    unknown = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "x", "workspace_id": "no-such-workspace"},
        headers=auth(token),
    )
    assert unknown.status_code == 404


async def test_session_list_titles_move_and_metadata(agent_client, agent_gateway, token):
    project = await _create(agent_client, token, "项目")
    first = await _chat(
        agent_client, agent_gateway, token, "第一条消息", workspace_id=project["id"]
    )
    second = await _chat(
        agent_client, agent_gateway, token, "第二条消息", workspace_id=project["id"]
    )

    sessions = await agent_client.get(
        f"/api/workspaces/{project['id']}/sessions", headers=auth(token)
    )
    assert sessions.status_code == 200, sessions.text
    rows = sessions.json()
    assert [row["session_id"] for row in rows] == [
        second["session_id"],
        first["session_id"],
    ]
    assert rows[0]["title"] == "第二条消息"
    assert rows[0]["message_count"] == 2
    assert rows[0]["agent"] == "chat"

    # 空会话标题为“新会话”，长消息截断到 80 字符
    empty = await _chat(agent_client, agent_gateway, token, "长" * 100, workspace_id=project["id"])
    meta = await agent_client.get(
        f"/api/agents/chat/chat/{empty['session_id']}", headers=auth(token)
    )
    assert len(meta.json()["title"]) == 80

    # 移动到默认工作区：原工作区列表消失，目标工作区出现
    default = await _default(agent_client, token)
    moved = await agent_client.patch(
        f"/api/agents/chat/chat/{first['session_id']}/workspace",
        json={"workspace_id": default["id"]},
        headers=auth(token),
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["workspace_id"] == default["id"]

    project_ids = [
        row["session_id"]
        for row in (
            await agent_client.get(f"/api/workspaces/{project['id']}/sessions", headers=auth(token))
        ).json()
    ]
    assert first["session_id"] not in project_ids
    default_ids = [
        row["session_id"]
        for row in (
            await agent_client.get(f"/api/workspaces/{default['id']}/sessions", headers=auth(token))
        ).json()
    ]
    assert first["session_id"] in default_ids

    # 移动到不属于自己的工作区：404
    other = await _create(agent_client, token, "另一个")
    missing = await agent_client.patch(
        f"/api/agents/chat/chat/{second['session_id']}/workspace",
        json={"workspace_id": "nope"},
        headers=auth(token),
    )
    assert missing.status_code == 404
    assert other["id"]


async def test_stored_title_is_preferred_and_survives_move(
    agent_client, agent_gateway, agent_db, token
):
    project = await _create(agent_client, token, "标题项目")
    chat = await _chat(
        agent_client, agent_gateway, token, "首条用户消息", workspace_id=project["id"]
    )
    session_id = chat["session_id"]

    row = await agent_db.get(ChatSession, session_id)
    assert row is not None
    row.title = "AI 会话标题"
    await agent_db.commit()

    sessions = await agent_client.get(
        f"/api/workspaces/{project['id']}/sessions", headers=auth(token)
    )
    assert sessions.json()[0]["title"] == "AI 会话标题"

    metadata = await agent_client.get(f"/api/agents/chat/chat/{session_id}", headers=auth(token))
    assert metadata.json()["title"] == "AI 会话标题"

    default = await _default(agent_client, token)
    moved = await agent_client.patch(
        f"/api/agents/chat/chat/{session_id}/workspace",
        json={"workspace_id": default["id"]},
        headers=auth(token),
    )
    assert moved.status_code == 200, moved.text

    default_sessions = await agent_client.get(
        f"/api/workspaces/{default['id']}/sessions", headers=auth(token)
    )
    assert default_sessions.json()[0]["title"] == "AI 会话标题"
    moved_metadata = await agent_client.get(
        f"/api/agents/chat/chat/{session_id}", headers=auth(token)
    )
    assert moved_metadata.json()["title"] == "AI 会话标题"
    assert moved_metadata.json()["workspace_id"] == default["id"]


async def test_rename_session_title_validation_and_ownership(
    agent_client, agent_gateway, token, token_b
):
    chat = await _chat(agent_client, agent_gateway, token, "原始消息")
    session_id = chat["session_id"]
    endpoint = f"/api/agents/chat/chat/{session_id}/title"

    before = (
        await agent_client.get(f"/api/agents/chat/chat/{session_id}", headers=auth(token))
    ).json()

    renamed = await agent_client.patch(endpoint, json={"title": "  新标题  "}, headers=auth(token))
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["title"] == "新标题"
    # 只改标题，不改变 updated_at（避免仅改名就改变会话排序）。
    assert renamed.json()["updated_at"] == before["updated_at"]

    metadata = (
        await agent_client.get(f"/api/agents/chat/chat/{session_id}", headers=auth(token))
    ).json()
    assert metadata["title"] == "新标题"
    assert metadata["updated_at"] == before["updated_at"]

    default = await _default(agent_client, token)
    sessions = await agent_client.get(
        f"/api/workspaces/{default['id']}/sessions", headers=auth(token)
    )
    assert any(
        row["session_id"] == session_id and row["title"] == "新标题" for row in sessions.json()
    )

    for bad_title in ("", "   ", "x" * 81, "第一行\n第二行"):
        response = await agent_client.patch(
            endpoint, json={"title": bad_title}, headers=auth(token)
        )
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["code"] == "invalid_title"

    # 非法请求不改变原标题。
    metadata = (
        await agent_client.get(f"/api/agents/chat/chat/{session_id}", headers=auth(token))
    ).json()
    assert metadata["title"] == "新标题"

    foreign = await agent_client.patch(endpoint, json={"title": "越权"}, headers=auth(token_b))
    assert foreign.status_code == 404

    missing = await agent_client.patch(
        "/api/agents/chat/chat/no-such-session/title",
        json={"title": "x"},
        headers=auth(token),
    )
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# 文件 API
# ---------------------------------------------------------------------------


async def test_workspace_files_upload_list_download_delete(agent_client, token):
    workspace = await _create(agent_client, token, "文件区")
    base = f"/api/workspaces/{workspace['id']}/files"

    upload = await agent_client.post(
        base,
        files={"files": ("a.txt", b"hello", "text/plain")},
        headers=auth(token),
    )
    assert upload.status_code == 200, upload.text
    assert upload.json()["uploaded"] == [{"path": "a.txt", "size": 5}]
    assert upload.json()["usage"] == {"bytes": 5, "files": 1}

    listing = await agent_client.get(base, headers=auth(token))
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert body["truncated"] is False
    assert body["usage"] == {"bytes": 5, "files": 1}
    [entry] = body["entries"]
    assert entry["name"] == "a.txt" and entry["type"] == "file" and entry["size"] == 5

    download = await agent_client.get(
        f"{base}/content", params={"path": "a.txt"}, headers=auth(token)
    )
    assert download.status_code == 200
    assert download.content == b"hello"
    assert "attachment" in download.headers["content-disposition"]
    assert download.headers["x-content-type-options"] == "nosniff"

    # 子目录 + 非空目录删除需要 recursive
    nested = await agent_client.post(
        base + "?path=sub",
        files={"files": ("b.txt", b"nested", "text/plain")},
        headers=auth(token),
    )
    assert nested.status_code == 200, nested.text
    refused = await agent_client.delete(base, params={"path": "sub"}, headers=auth(token))
    assert refused.status_code == 400
    assert refused.json()["detail"]["code"] == "workspace_path_invalid"
    removed = await agent_client.delete(
        base, params={"path": "sub", "recursive": "true"}, headers=auth(token)
    )
    assert removed.status_code == 200
    assert (
        await agent_client.get(base, params={"path": "sub"}, headers=auth(token))
    ).status_code == 400

    deleted = await agent_client.delete(base, params={"path": "a.txt"}, headers=auth(token))
    assert deleted.status_code == 200
    empty = await agent_client.get(base, headers=auth(token))
    assert empty.json()["entries"] == []


async def test_workspace_files_reject_traversal_and_symlink_escape(agent_client, token, agent_app):
    workspace = await _create(agent_client, token, "安全")
    base = f"/api/workspaces/{workspace['id']}/files"

    escaped = await agent_client.get(
        f"{base}/content", params={"path": "../../etc/passwd"}, headers=auth(token)
    )
    assert escaped.status_code == 400
    assert escaped.json()["detail"]["code"] == "workspace_path_invalid"

    absolute = await agent_client.get(
        f"{base}/content", params={"path": "/etc/passwd"}, headers=auth(token)
    )
    assert absolute.status_code == 400

    bad_name = await agent_client.post(
        base,
        files={"files": ("../evil.txt", b"x", "text/plain")},
        headers=auth(token),
    )
    assert bad_name.status_code == 400

    # 工作区内指向外部的符号链接在 resolve() 后越界，必须拒绝
    root = Path(agent_app.state.settings.workspace_root)
    ws_dir = root / str(workspace["user_id"]) / "workspaces" / workspace["id"]
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "link").symlink_to("/etc/passwd")
    symlink = await agent_client.get(
        f"{base}/content", params={"path": "link"}, headers=auth(token)
    )
    assert symlink.status_code == 400
    assert "workspace_path_invalid" == symlink.json()["detail"]["code"]


async def test_workspace_upload_quotas(
    monkeypatch, tmp_path, live_server, agent_database_url, token
):
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", str(tmp_path / "quota-root"))
    monkeypatch.setenv("AGENT_MAX_FILE_BYTES", "100")
    monkeypatch.setenv("AGENT_MAX_WORKSPACE_BYTES", "10")
    monkeypatch.setenv("AGENT_MAX_WORKSPACE_FILES", "2")

    from agent_runtime.app import create_app

    app = create_app(llm_gateway=FakeGateway())
    async with LifespanManager(app):
        async with async_client(app) as client:
            workspace = await _create(client, token, "配额")
            base = f"/api/workspaces/{workspace['id']}/files"

            too_big = await client.post(
                base,
                files={"files": ("big.bin", b"x" * 101, "application/octet-stream")},
                headers=auth(token),
            )
            assert too_big.status_code == 413
            assert too_big.json()["detail"]["code"] == "workspace_quota_exceeded"

            first_ok = await client.post(
                base,
                files={"files": ("a.txt", b"12345678", "text/plain")},
                headers=auth(token),
            )
            assert first_ok.status_code == 200, first_ok.text
            over_total = await client.post(
                base,
                files={"files": ("b.txt", b"12345678", "text/plain")},
                headers=auth(token),
            )
            assert over_total.status_code == 413

            assert (
                await client.post(
                    base,
                    files={"files": ("c.txt", b"1", "text/plain")},
                    headers=auth(token),
                )
            ).status_code == 200
            over_count = await client.post(
                base,
                files={"files": ("d.txt", b"1", "text/plain")},
                headers=auth(token),
            )
            assert over_count.status_code == 413
            # 失败的上传不落盘
            listing = await client.get(base, headers=auth(token))
            names = {entry["name"] for entry in listing.json()["entries"]}
            assert names == {"a.txt", "c.txt"}


# ---------------------------------------------------------------------------
# 删除
# ---------------------------------------------------------------------------


async def test_delete_confirm_default_and_counts(agent_client, agent_gateway, token):
    default = await _default(agent_client, token)
    workspace = await _create(agent_client, token, "待删除")
    chat = await _chat(agent_client, agent_gateway, token, "要删了", workspace_id=workspace["id"])
    upload = await agent_client.post(
        f"/api/workspaces/{workspace['id']}/files",
        files={"files": ("keep.txt", b"1234", "text/plain")},
        headers=auth(token),
    )
    assert upload.status_code == 200

    missing_confirm = await agent_client.request(
        "DELETE", f"/api/workspaces/{workspace['id']}", headers=auth(token)
    )
    assert missing_confirm.status_code == 400
    assert missing_confirm.json()["detail"]["code"] == "workspace_confirm_mismatch"

    wrong = await agent_client.request(
        "DELETE",
        f"/api/workspaces/{workspace['id']}",
        json={"confirm_name": "不对"},
        headers=auth(token),
    )
    assert wrong.status_code == 400

    default_delete = await agent_client.request(
        "DELETE",
        f"/api/workspaces/{default['id']}",
        json={"confirm_name": default["name"]},
        headers=auth(token),
    )
    assert default_delete.status_code == 409
    assert default_delete.json()["detail"]["code"] == "default_workspace_undeletable"

    deleted = await agent_client.request(
        "DELETE",
        f"/api/workspaces/{workspace['id']}",
        json={"confirm_name": "待删除"},
        headers=auth(token),
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"deleted": {"sessions": 1, "files": 1}}

    assert (
        await agent_client.get(f"/api/agents/chat/chat/{chat['session_id']}", headers=auth(token))
    ).status_code == 404
    remaining = {item["id"] for item in await _workspaces(agent_client, token)}
    assert workspace["id"] not in remaining
