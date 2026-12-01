"""工作区端到端集成测试（tasks 6.1）。

这些用例通过真实 FastAPI 应用、真实 Hub Server 鉴权与按用例迁移到 head 的独立
数据库，验证跨会话的工作区语义：

1. 同一工作区的两个会话共享同一份工作区文件；
2. 不同工作区的会话互不可见对方文件；
3. 删除工作区级联删除其会话与文件；
4. 聊天不传 ``workspace_id`` 时落到用户的默认工作区；
5. 首轮生成会话标题、手动改名、条件更新不覆盖手动标题、旧会话回退；
6. 自动上下文压缩在无需手动 ``/compact`` 的情况下触发，且手动接口不可用。

应用 fixture 与 API 辅助函数沿用 ``tests/test_workspace_management.py`` 的模式：
工作区根目录用 ``tmp_path`` 隔离，LangGraph 使用内存实现。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from agent_runtime.framework.llm import FakeGateway
from agent_runtime.framework.presets import resume as resume_preset
from agent_runtime.history import create_session
from agent_runtime.models import ChatSession, Message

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


# ---------------------------------------------------------------------------
# 5. 会话标题：首轮生成、手动改名、条件更新与旧会话回退
# ---------------------------------------------------------------------------


async def _chat_with_title(
    client,
    gateway: FakeGateway,
    token: str,
    message: str,
    title: str,
    **extra,
) -> dict:
    """按“主回复 -> 标题回复”的顺序脚本化网关，并发送首轮聊天。"""
    gateway.add(f"回复：{message}")
    gateway.add(title)
    response = await client.post(
        "/api/agents/chat/chat",
        json={"message": message, **extra},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "completed", body
    return body


async def _session_metadata(client, token: str, session_id: str, agent: str = "chat") -> dict:
    response = await client.get(f"/api/agents/{agent}/chat/{session_id}", headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def _workspace_sessions(client, token: str, workspace_id: str) -> list[dict]:
    response = await client.get(f"/api/workspaces/{workspace_id}/sessions", headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


class TestSessionTitlesEndToEnd:
    """标题生成、改名与条件更新走真实 HTTP 与真实数据库。"""

    @pytest.fixture
    def session_titles_enabled(self):
        """共享 fixture 默认关闭标题生成；本类用例显式打开。"""
        return True

    async def test_first_chat_title_in_session_list_and_metadata(
        self, agent_client, agent_gateway, token
    ):
        workspace = await _create(agent_client, token, "标题工作区")
        body = await _chat_with_title(
            agent_client,
            agent_gateway,
            token,
            "帮我规划一次三天的旅行",
            "三天旅行规划",
            workspace_id=workspace["id"],
        )
        session_id = body["session_id"]

        # 首轮主回复之后多了一次标题调用：无工具、低温度。
        assert len(agent_gateway.seen) == 2
        assert agent_gateway.seen[1]["tools"] is None
        assert agent_gateway.seen[1]["config"].temperature == 0.2

        metadata = await _session_metadata(agent_client, token, session_id)
        assert metadata["title"] == "三天旅行规划"

        sessions = await _workspace_sessions(agent_client, token, workspace["id"])
        [row] = [item for item in sessions if item["session_id"] == session_id]
        assert row["title"] == "三天旅行规划"

    async def test_manual_rename_updates_session_list_and_metadata(
        self, agent_client, agent_gateway, token
    ):
        chat = await _chat_with_title(
            agent_client, agent_gateway, token, "原始会话", "自动生成的标题"
        )
        session_id = chat["session_id"]

        renamed = await agent_client.patch(
            f"/api/agents/chat/chat/{session_id}/title",
            json={"title": "  手动重命名标题  "},
            headers=auth(token),
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["title"] == "手动重命名标题"

        metadata = await _session_metadata(agent_client, token, session_id)
        assert metadata["title"] == "手动重命名标题"

        default = await _default(agent_client, token)
        sessions = await _workspace_sessions(agent_client, token, default["id"])
        assert any(
            item["session_id"] == session_id and item["title"] == "手动重命名标题"
            for item in sessions
        )

    async def test_auto_title_does_not_overwrite_manual_title(
        self, agent_client, agent_gateway, agent_db, token, monkeypatch
    ):
        async def saved(name, arguments, tok, url):
            return True, {"id": 1}

        monkeypatch.setattr(resume_preset, "call_mcp_tool", saved)
        agent_gateway.add(
            "",
            [
                {
                    "name": "save_resume",
                    "arguments": {"title": "张三", "content": "简历正文"},
                    "id": "call-1",
                }
            ],
        )

        pending = await agent_client.post(
            "/api/agents/resume/chat",
            json={"message": "保存简历"},
            headers=auth(token),
        )
        assert pending.status_code == 200, pending.text
        pending_body = pending.json()
        assert pending_body["status"] == "requires_approval"
        session_id = pending_body["session_id"]

        # 首轮暂停在审批，自动标题尚未生成；此时用户手动改名。
        renamed = await agent_client.patch(
            f"/api/agents/resume/chat/{session_id}/title",
            json={"title": "手动标题优先"},
            headers=auth(token),
        )
        assert renamed.status_code == 200, renamed.text

        # 审批完成路径会尝试自动生成标题，但已有标题必须保持不变。
        agent_gateway.add("已保存。")
        completed = await agent_client.post(
            f"/api/agents/resume/chat/{session_id}/approvals/{pending_body['approval']['id']}",
            json={"decision": "approve"},
            headers=auth(token),
        )
        assert completed.status_code == 200, completed.text
        assert completed.json()["status"] == "completed"

        # 会话已有标题：只有工具调用与最终回复两次模型调用，没有标题调用。
        assert len(agent_gateway.seen) == 2

        row = await agent_db.get(ChatSession, session_id)
        assert row is not None and row.title == "手动标题优先"

        metadata = await _session_metadata(agent_client, token, session_id, agent="resume")
        assert metadata["title"] == "手动标题优先"

        default = await _default(agent_client, token)
        sessions = await _workspace_sessions(agent_client, token, default["id"])
        assert any(
            item["session_id"] == session_id and item["title"] == "手动标题优先"
            for item in sessions
        )

    async def test_old_session_without_title_falls_back_to_first_user_message(
        self, agent_client, agent_db, token
    ):
        workspace = await _create(agent_client, token, "旧会话工作区")
        # 模拟升级前创建的会话：直接写入会话与首条消息，title 保持 NULL。
        session_id = await create_session(
            workspace["user_id"], "chat", workspace["id"], session=agent_db
        )
        agent_db.add(
            Message(
                session_id=session_id,
                role="user",
                content="  旧会话的\n第一条   用户消息  ",
            )
        )
        await agent_db.commit()

        row = await agent_db.get(ChatSession, session_id)
        assert row is not None and row.title is None

        metadata = await _session_metadata(agent_client, token, session_id)
        assert metadata["title"] == "旧会话的 第一条 用户消息"

        sessions = await _workspace_sessions(agent_client, token, workspace["id"])
        [listed] = [item for item in sessions if item["session_id"] == session_id]
        assert listed["title"] == "旧会话的 第一条 用户消息"


# ---------------------------------------------------------------------------
# 6. 自动上下文压缩：无需手动 /compact，手动接口不可用
# ---------------------------------------------------------------------------

COMPRESSION_SUMMARY = json.dumps(
    {
        "goal": "完成长任务",
        "constraints": ["中文"],
        "decisions": [],
        "completed_actions": ["读取任务"],
        "artifacts": [],
        "open_questions": [],
        "next_steps": ["继续"],
    },
    ensure_ascii=False,
)


async def test_automatic_compression_without_manual_compact(
    agent_client, agent_db, agent_gateway, token
):
    # ``_chat`` 自带脚本：主回复 "re:开始"。
    first = await _chat(agent_client, agent_gateway, token, "开始")
    session_id = first["session_id"]

    context = await agent_client.get(
        f"/api/agents/chat/chat/{session_id}/context", headers=auth(token)
    )
    assert context.status_code == 200, context.text
    assert context.json()["threshold_tokens"] > 0

    # 手动压缩接口已移除，用户无需也不能调用。
    compacted = await agent_client.post(
        f"/api/agents/chat/chat/{session_id}/compact", headers=auth(token)
    )
    assert compacted.status_code in (404, 405)

    # 注入长历史并清掉 LangGraph thread，让下一次运行重建输入并触发自动压缩。
    chunk = "x" * 60_000
    agent_db.add_all(
        [Message(session_id=session_id, role="user", content=f"任务{i} {chunk}") for i in range(12)]
        + [
            Message(session_id=session_id, role="assistant", content=f"结果{i} {chunk}")
            for i in range(12)
        ]
    )
    await agent_db.commit()

    session_row = await agent_db.get(ChatSession, session_id)
    assert session_row is not None
    session_row.langgraph_thread_id = None
    await agent_db.commit()

    agent_gateway.add(COMPRESSION_SUMMARY)
    agent_gateway.add("自动压缩后继续")

    second = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["status"] == "completed"
    assert body["reply"] == "自动压缩后继续"

    events = await agent_client.get(
        f"/api/agents/chat/chat/{session_id}/events", headers=auth(token)
    )
    assert "context_compressed" in [event["kind"] for event in events.json()]

    from agent_runtime.context.store import get_active_summary

    summary = await get_active_summary(agent_db, session_id)
    assert summary is not None
