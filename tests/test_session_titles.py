"""AI 会话标题：生成/清洗/失败降级，以及首轮与审批完成路径的集成覆盖。"""

from __future__ import annotations

import asyncio

import pytest
from agent_runtime.framework.config import Settings
from agent_runtime.framework.llm import LLMConfig, LLMResponse
from agent_runtime.framework.presets import resume as resume_preset
from agent_runtime.history import create_session
from agent_runtime.models import ChatSession
from agent_runtime.session_titles import generate_session_title, sanitize_title
from agent_runtime.workspaces.service import ensure_default_workspace_id
from sqlalchemy import select

from tests.conftest import login, register
from tests.fakes import FakeGateway


@pytest.fixture
def session_titles_enabled():
    """本文件的 app 集成测试需要标题生成开启。"""
    return True


class TitleAwareGateway(FakeGateway):
    """脚本化网关；``fail_titles`` 为真时让标题调用失败。"""

    def __init__(self):
        super().__init__()
        self.fail_titles = False

    async def chat(self, messages, tools, config):
        if self.fail_titles and any(
            "会话标题生成器" in str(message.get("content") or "") for message in messages
        ):
            raise RuntimeError("title backend down")
        return await super().chat(messages, tools, config)


@pytest.fixture
def agent_gateway():
    return TitleAwareGateway()


@pytest.fixture
async def token(client):
    await register(client, "titleuser")
    return (await login(client, "titleuser"))["access_token"]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _chat(client, token: str, message: str, session_id: str | None = None, agent="chat"):
    payload = {"message": message}
    if session_id is not None:
        payload["session_id"] = session_id
    response = await client.post(f"/api/agents/{agent}/chat", json=payload, headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def _metadata(client, token: str, session_id: str, agent="chat") -> dict:
    response = await client.get(f"/api/agents/{agent}/chat/{session_id}", headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def _sessions(client, token: str, workspace_id: str) -> list[dict]:
    response = await client.get(f"/api/workspaces/{workspace_id}/sessions", headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# 单元：清洗、生成与失败降级
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("  你好   世界  ", "你好 世界"),
        ('"AI 标题"', "AI 标题"),
        ("`代码会话`", "代码会话"),
        ("**标题：**AI 标题**", "AI 标题"),
        ("标题：项目规划", "项目规划"),
        ("Title: Quick Chat", "Quick Chat"),
        ("### 学习计划", "学习计划"),
        ("", ""),
        ("   \n\t ", ""),
    ],
)
def test_sanitize_title(raw, expected):
    assert sanitize_title(raw, 30) == expected


def test_sanitize_title_truncates_to_limit():
    assert sanitize_title("一" * 80, 10) == "一" * 10


def _settings(**overrides) -> Settings:
    values = {
        "session_title_enabled": True,
        "session_title_max_chars": 30,
        "session_title_timeout": 10,
    }
    values.update(overrides)
    return Settings(**values)


def _config() -> LLMConfig:
    return LLMConfig(provider="injected", base_url="", api_key="", model="m")


async def _new_session(agent_db, user_id: int = 1) -> str:
    workspace_id = await ensure_default_workspace_id(user_id, agent_db)
    return await create_session(user_id, "chat", workspace_id, session=agent_db)


async def _read_title(agent_db, session_id: str) -> str | None:
    return await agent_db.scalar(
        select(ChatSession.title).where(ChatSession.session_id == session_id)
    )


async def test_generate_session_title_persists_cleaned_title(agent_db):
    session_id = await _new_session(agent_db)
    gateway = FakeGateway([LLMResponse(content='  "  AI  标题 "  ')])

    title = await generate_session_title(
        session=agent_db,
        session_id=session_id,
        user_message="帮我规划旅行",
        assistant_reply="好的，我们分三天安排。",
        gateway=gateway,
        config=_config(),
        settings=_settings(),
    )

    assert title == "AI 标题"
    assert await _read_title(agent_db, session_id) == "AI 标题"
    assert gateway.seen[0]["tools"] is None
    assert gateway.seen[0]["config"].temperature == 0.2
    assert gateway.seen[0]["config"].reasoning_effort is None
    prompt_text = "\n".join(message["content"] for message in gateway.seen[0]["messages"])
    assert "帮我规划旅行" in prompt_text
    assert "三天安排" in prompt_text


async def test_generate_session_title_empty_result_keeps_title_null(agent_db):
    session_id = await _new_session(agent_db)
    gateway = FakeGateway([LLMResponse(content="   \n  ")])

    title = await generate_session_title(
        session=agent_db,
        session_id=session_id,
        user_message="你好",
        assistant_reply="你好",
        gateway=gateway,
        config=_config(),
        settings=_settings(),
    )

    assert title is None
    assert await _read_title(agent_db, session_id) is None


async def test_generate_session_title_timeout_keeps_title_null(agent_db):
    session_id = await _new_session(agent_db)

    class SlowGateway:
        async def chat(self, messages, tools, config):
            await asyncio.sleep(0.05)
            return LLMResponse(content="太晚了")

    title = await generate_session_title(
        session=agent_db,
        session_id=session_id,
        user_message="你好",
        assistant_reply="你好",
        gateway=SlowGateway(),
        config=_config(),
        settings=_settings(session_title_timeout=0.01),
    )

    assert title is None
    assert await _read_title(agent_db, session_id) is None


async def test_generate_session_title_exception_is_swallowed(agent_db):
    session_id = await _new_session(agent_db)

    class BrokenGateway:
        async def chat(self, messages, tools, config):
            raise RuntimeError("boom")

    title = await generate_session_title(
        session=agent_db,
        session_id=session_id,
        user_message="你好",
        assistant_reply="你好",
        gateway=BrokenGateway(),
        config=_config(),
        settings=_settings(),
    )

    assert title is None
    assert await _read_title(agent_db, session_id) is None


async def test_generate_session_title_does_not_overwrite_existing_title(agent_db):
    session_id = await _new_session(agent_db)
    row = await agent_db.get(ChatSession, session_id)
    assert row is not None
    row.title = "手动标题"
    await agent_db.commit()

    gateway = FakeGateway([LLMResponse(content="自动标题")])
    await generate_session_title(
        session=agent_db,
        session_id=session_id,
        user_message="你好",
        assistant_reply="你好",
        gateway=gateway,
        config=_config(),
        settings=_settings(),
    )

    assert await _read_title(agent_db, session_id) == "手动标题"


async def test_generate_session_title_disabled_does_not_call_model(agent_db):
    session_id = await _new_session(agent_db)
    gateway = FakeGateway([])

    title = await generate_session_title(
        session=agent_db,
        session_id=session_id,
        user_message="你好",
        assistant_reply="你好",
        gateway=gateway,
        config=_config(),
        settings=_settings(session_title_enabled=False),
    )

    assert title is None
    assert gateway.seen == []


# ---------------------------------------------------------------------------
# 集成：首轮、第二轮、失败与审批完成路径
# ---------------------------------------------------------------------------


async def test_first_turn_generates_title_in_metadata_and_workspace_list(
    agent_client, agent_gateway, token
):
    agent_gateway.add("你好，我是助手。")
    agent_gateway.add("打招呼会话")

    body = await _chat(agent_client, token, "你好")
    assert body["status"] == "completed"
    session_id = body["session_id"]

    # 标题调用使用低温度、无思考等级、无工具。
    title_call = agent_gateway.seen[1]
    assert title_call["tools"] is None
    assert title_call["config"].temperature == 0.2
    assert title_call["config"].reasoning_effort is None

    metadata = await _metadata(agent_client, token, session_id)
    assert metadata["title"] == "打招呼会话"

    workspaces = (await agent_client.get("/api/workspaces", headers=auth(token))).json()
    default = next(item for item in workspaces if item["is_default"])
    sessions = await _sessions(agent_client, token, default["id"])
    assert any(row["session_id"] == session_id and row["title"] == "打招呼会话" for row in sessions)


async def test_second_turn_does_not_regenerate_title(agent_client, agent_gateway, token):
    agent_gateway.add("第一轮回复")
    agent_gateway.add("首轮标题")
    first = await _chat(agent_client, token, "第一轮")
    calls_after_first = len(agent_gateway.seen)
    assert calls_after_first == 2

    agent_gateway.add("第二轮回复")
    second = await _chat(agent_client, token, "第二轮", session_id=first["session_id"])
    assert second["status"] == "completed"

    # 第二轮只有主模型调用；不再触发标题调用。
    assert len(agent_gateway.seen) == calls_after_first + 1
    assert (await _metadata(agent_client, token, first["session_id"]))["title"] == "首轮标题"


async def test_title_failure_still_returns_completed_with_fallback(
    agent_client, agent_gateway, token
):
    agent_gateway.fail_titles = True
    agent_gateway.add("回复正常")

    body = await _chat(agent_client, token, "第一条用户消息")
    assert body["status"] == "completed"
    assert body["reply"] == "回复正常"

    metadata = await _metadata(agent_client, token, body["session_id"])
    assert metadata["title"] == "第一条用户消息"


async def test_approval_completion_generates_title(agent_client, agent_gateway, token, monkeypatch):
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
    agent_gateway.add("已保存。")
    agent_gateway.add("保存简历会话")

    pending = await _chat(agent_client, token, "保存简历", agent="resume")
    assert pending["status"] == "requires_approval"

    response = await agent_client.post(
        f"/api/agents/resume/chat/{pending['session_id']}/approvals/{pending['approval']['id']}",
        json={"decision": "approve"},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed"

    metadata = await _metadata(agent_client, token, pending["session_id"], agent="resume")
    assert metadata["title"] == "保存简历会话"
