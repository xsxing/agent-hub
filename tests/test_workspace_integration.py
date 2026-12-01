"""工作区端到端集成测试（tasks 6.1）。

这些用例通过真实 FastAPI 应用、真实 Hub Server 鉴权与按用例迁移到 head 的独立
数据库，验证跨会话的工作区语义：

1. 同一工作区的两个会话共享同一份工作区文件；
2. 不同工作区的会话互不可见对方文件；
3. 删除工作区级联删除其会话与文件；
4. 聊天不传 ``workspace_id`` 时落到用户的默认工作区。

应用 fixture 与 API 辅助函数沿用 ``tests/test_workspace_management.py`` 的模式：
工作区根目录用 ``tmp_path`` 隔离，LangGraph 使用内存实现。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from agent_runtime.framework.llm import FakeGateway

from tests.conftest import login, register
from tests.test_workspace_management import _chat, _create, _default, _workspaces, auth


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
    await register(client, "wsintuser")
    return (await login(client, "wsintuser"))["access_token"]


async def _session_workspace(client, token: str, session_id: str) -> str:
    """读取会话元数据，返回会话归属的工作区 id。"""
    response = await client.get(f"/api/agents/chat/chat/{session_id}", headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()["workspace_id"]


async def _upload(client, token: str, workspace_id: str, name: str, content: bytes):
    response = await client.post(
        f"/api/workspaces/{workspace_id}/files",
        files={"files": (name, content, "text/plain")},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _download(client, token: str, workspace_id: str, path: str):
    return await client.get(
        f"/api/workspaces/{workspace_id}/files/content",
        params={"path": path},
        headers=auth(token),
    )


# ---------------------------------------------------------------------------
# 1. 同一工作区跨会话共享文件
# ---------------------------------------------------------------------------


async def test_sessions_in_same_workspace_share_files(agent_client, agent_gateway, token):
    workspace = await _create(agent_client, token, "共享项目")
    writer = await _chat(
        agent_client, agent_gateway, token, "我是写入方", workspace_id=workspace["id"]
    )
    reader = await _chat(
        agent_client, agent_gateway, token, "我是读取方", workspace_id=workspace["id"]
    )

    # 两个会话都解析到同一个工作区
    writer_ws = await _session_workspace(agent_client, token, writer["session_id"])
    reader_ws = await _session_workspace(agent_client, token, reader["session_id"])
    assert writer_ws == workspace["id"]
    assert reader_ws == workspace["id"]

    # 通过写入方会话的工作区上传文件
    await _upload(agent_client, token, writer_ws, "shared.txt", b"same-workspace")

    # 通过读取方会话解析出的工作区读取同一份文件
    downloaded = await _download(agent_client, token, reader_ws, "shared.txt")
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content == b"same-workspace"

    # 会话列表也表明两者属于同一工作区
    sessions = await agent_client.get(
        f"/api/workspaces/{workspace['id']}/sessions", headers=auth(token)
    )
    assert sessions.status_code == 200, sessions.text
    session_ids = {row["session_id"] for row in sessions.json()}
    assert {writer["session_id"], reader["session_id"]} <= session_ids


# ---------------------------------------------------------------------------
# 2. 不同工作区互相隔离
# ---------------------------------------------------------------------------


async def test_sessions_in_different_workspaces_are_isolated(agent_client, agent_gateway, token):
    workspace_a = await _create(agent_client, token, "隔离 A")
    workspace_b = await _create(agent_client, token, "隔离 B")
    session_a = await _chat(
        agent_client, agent_gateway, token, "A 的会话", workspace_id=workspace_a["id"]
    )
    session_b = await _chat(
        agent_client, agent_gateway, token, "B 的会话", workspace_id=workspace_b["id"]
    )

    assert (
        await _session_workspace(agent_client, token, session_a["session_id"]) == workspace_a["id"]
    )
    assert (
        await _session_workspace(agent_client, token, session_b["session_id"]) == workspace_b["id"]
    )

    await _upload(agent_client, token, workspace_a["id"], "secret.txt", b"only-a")

    # B 工作区看不到 A 的文件，也无法按路径读到
    listing_b = await agent_client.get(
        f"/api/workspaces/{workspace_b['id']}/files", headers=auth(token)
    )
    assert listing_b.status_code == 200, listing_b.text
    assert listing_b.json()["entries"] == []
    missing = await _download(agent_client, token, workspace_b["id"], "secret.txt")
    assert missing.status_code == 400
    assert missing.json()["detail"]["code"] == "workspace_path_invalid"

    # 同名文件在两个工作区各存一份，内容互不影响
    await _upload(agent_client, token, workspace_b["id"], "secret.txt", b"only-b")
    from_a = await _download(agent_client, token, workspace_a["id"], "secret.txt")
    from_b = await _download(agent_client, token, workspace_b["id"], "secret.txt")
    assert from_a.content == b"only-a"
    assert from_b.content == b"only-b"


# ---------------------------------------------------------------------------
# 3. 删除工作区级联删除会话与文件
# ---------------------------------------------------------------------------


async def test_delete_workspace_cascades_sessions_and_files(
    agent_client, agent_app, agent_gateway, token
):
    workspace = await _create(agent_client, token, "待级联删除")
    first = await _chat(
        agent_client, agent_gateway, token, "第一个会话", workspace_id=workspace["id"]
    )
    second = await _chat(
        agent_client, agent_gateway, token, "第二个会话", workspace_id=workspace["id"]
    )
    await _upload(agent_client, token, workspace["id"], "gone.txt", b"bye")

    ws_dir = (
        Path(agent_app.state.settings.workspace_root)
        / str(workspace["user_id"])
        / "workspaces"
        / workspace["id"]
    )
    assert ws_dir.is_dir()

    deleted = await agent_client.request(
        "DELETE",
        f"/api/workspaces/{workspace['id']}",
        json={"confirm_name": "待级联删除"},
        headers=auth(token),
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"deleted": {"sessions": 2, "files": 1}}

    # 会话不可再访问
    for session in (first, second):
        meta = await agent_client.get(
            f"/api/agents/chat/chat/{session['session_id']}", headers=auth(token)
        )
        assert meta.status_code == 404

    # 工作区与文件均消失
    remaining = {item["id"] for item in await _workspaces(agent_client, token)}
    assert workspace["id"] not in remaining
    files = await agent_client.get(f"/api/workspaces/{workspace['id']}/files", headers=auth(token))
    assert files.status_code == 404
    assert files.json()["detail"]["code"] == "workspace_not_found"
    assert not ws_dir.exists()


# ---------------------------------------------------------------------------
# 4. 不传 workspace_id 时落到默认工作区
# ---------------------------------------------------------------------------


async def test_chat_without_workspace_id_uses_default_workspace(agent_client, agent_gateway, token):
    # 首次操作就是聊天：默认工作区应由聊天路径懒创建，而不是提前列工作区
    chat = await _chat(agent_client, agent_gateway, token, "默认工作区会话")

    default = await _default(agent_client, token)
    assert default["is_default"] is True
    assert await _session_workspace(agent_client, token, chat["session_id"]) == default["id"]

    sessions = await agent_client.get(
        f"/api/workspaces/{default['id']}/sessions", headers=auth(token)
    )
    assert sessions.status_code == 200, sessions.text
    assert chat["session_id"] in {row["session_id"] for row in sessions.json()}

    # 默认工作区的文件对该会话可见
    await _upload(agent_client, token, default["id"], "default.txt", b"in-default")
    downloaded = await _download(agent_client, token, default["id"], "default.txt")
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content == b"in-default"
