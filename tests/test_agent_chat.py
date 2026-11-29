"""日常聊天 agent 端点测试：POST /api/chat、GET /api/chat/<session_id>/messages。

fake deepseek 覆盖 conftest 的 agent_deepseek 注入；鉴权用 live_server
（Hub Server真跑起来）注册+登录签发的真实令牌，数据库是每个用例独立的已迁移库。
"""

from datetime import datetime

import pytest
from agent_runtime.chat_agent import MAX_HISTORY, SYSTEM_PROMPT, build_messages
from agent_runtime.deepseek import DeepseekError
from sqlalchemy import select

from tests.conftest import login, register


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def agent_deepseek():
    """记录收到的 messages 并回声回复的 fake（覆盖 conftest 的默认 None）。"""
    seen = []
    overrides = []

    def fake(messages, tools=None, temperature=0.3, session_override=None):
        overrides.append(session_override)
        seen.append(list(messages))
        return "收到：" + messages[-1]["content"], []

    fake.seen = seen
    fake.overrides = overrides
    return fake


@pytest.fixture
def token(client):
    register(client, "chatuser")
    return login(client, "chatuser")["access_token"]


@pytest.fixture
def token_a(client):
    register(client, "alice")
    return login(client, "alice")["access_token"]


@pytest.fixture
def token_b(client):
    register(client, "bob")
    return login(client, "bob")["access_token"]


# —— POST /api/chat ——


def test_chat_requires_token_401(agent_client):
    response = agent_client.post("/api/chat", json={"message": "你好"})
    assert response.status_code == 401
    assert response.get_json() == {"error": "unauthorized"}


def test_chat_first_message_creates_session(agent_client, token):
    response = agent_client.post("/api/chat", json={"message": "你好"}, headers=auth(token))
    assert response.status_code == 200
    data = response.get_json()
    assert data["session_id"]  # 自动建会话，session_id 非空
    assert data["reply"] == "收到：你好"


def test_chat_context_carries_history(agent_client, agent_deepseek, token):
    first = agent_client.post("/api/chat", json={"message": "第一条"}, headers=auth(token))
    sid = first.get_json()["session_id"]

    second = agent_client.post(
        "/api/chat", json={"session_id": sid, "message": "第二条"}, headers=auth(token)
    )
    assert second.status_code == 200
    assert second.get_json() == {"session_id": sid, "reply": "收到：第二条"}

    # 第一次调用：system + 本次用户消息
    assert agent_deepseek.seen[0] == [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "第一条"},
    ]
    # 第二次调用：上下文连贯——包含第一轮的 user+assistant，新消息在最后，不重复
    assert agent_deepseek.seen[1] == [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "第一条"},
        {"role": "assistant", "content": "收到：第一条"},
        {"role": "user", "content": "第二条"},
    ]


def test_chat_wrong_users_session_404(agent_client, token_a, token_b):
    first = agent_client.post("/api/chat", json={"message": "a 的消息"}, headers=auth(token_a))
    sid = first.get_json()["session_id"]

    # b 用 a 的 session_id 发消息 → 404（不区分"不存在/他人会话"，不泄漏存在性）
    hijack = agent_client.post(
        "/api/chat", json={"session_id": sid, "message": "b 的消息"}, headers=auth(token_b)
    )
    assert hijack.status_code == 404
    assert hijack.get_json() == {"error": "not_found", "message": "会话不存在"}

    # b 的消息没有写进 a 的会话
    history = agent_client.get(f"/api/chat/{sid}/messages", headers=auth(token_a))
    assert all(row["content"] != "b 的消息" for row in history.get_json())

    # b 直接读 a 的会话历史也是 404
    assert agent_client.get(f"/api/chat/{sid}/messages", headers=auth(token_b)).status_code == 404


def test_chat_unknown_session_404(agent_client, token):
    response = agent_client.post(
        "/api/chat", json={"session_id": "no-such-session", "message": "你好"}, headers=auth(token)
    )
    assert response.status_code == 404
    assert response.get_json() == {"error": "not_found", "message": "会话不存在"}


def test_chat_rejects_resume_kind_session(agent_client, agent_app, token):
    """chat 端点只认 kind="chat" 的会话；resume 会话同样 404（归属+种类一起校验）。"""
    from agent_runtime.app import verify_user
    from agent_runtime.history import create_session

    user_id = verify_user(token, agent_app.config["HUB_SERVER_URL"])["id"]
    with agent_app.app_context():
        resume_sid = create_session(user_id, "resume")

    post = agent_client.post(
        "/api/chat", json={"session_id": resume_sid, "message": "你好"}, headers=auth(token)
    )
    assert post.status_code == 404
    get = agent_client.get(f"/api/chat/{resume_sid}/messages", headers=auth(token))
    assert get.status_code == 404


@pytest.mark.parametrize(
    "payload",
    [
        "not-a-dict",  # JSON 但不是对象
        {},  # 缺 message
        {"message": 123},  # message 不是字符串
        {"message": "   "},  # message 纯空白
        {"message": "你好", "session_id": 123},  # session_id 不是字符串
    ],
)
def test_chat_invalid_body_400(agent_client, token, payload):
    response = agent_client.post("/api/chat", json=payload, headers=auth(token))
    assert response.status_code == 400
    data = response.get_json()
    assert data["error"] == "invalid_request"
    assert data["message"]


def test_chat_missing_body_400(agent_client, token):
    response = agent_client.post("/api/chat", headers=auth(token))
    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_request"


def test_deepseek_failure_maps_to_502(monkeypatch, live_server, agent_database_url, client):
    """DeepseekError → 502 {"error": "llm_unavailable"}；用户消息已落库、无 assistant 回复。"""
    from agent_runtime.app import create_app
    from agent_runtime.extensions import db
    from agent_runtime.models import ChatSession, Message

    def failing(messages, tools=None, temperature=0.3):
        raise DeepseekError("api", "内部错误细节不应外泄")

    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    app = create_app(deepseek=failing)
    fail_client = app.test_client()

    # 注册+登录走Hub Server（client fixture），聊天走 agent 服务（fail_client）
    register(client, "deepfail")
    token = login(client, "deepfail")["access_token"]

    response = fail_client.post("/api/chat", json={"message": "你好"}, headers=auth(token))
    assert response.status_code == 502
    data = response.get_json()
    assert data["error"] == "llm_unavailable"
    assert "内部错误细节" not in data["message"]  # 不泄漏内部异常细节

    # 调用失败但用户消息已存储，且没有 assistant 回复
    with app.app_context():
        session_row = db.session.scalars(
            select(ChatSession).where(ChatSession.user_id == 1)
        ).first()
        rows = db.session.scalars(
            select(Message).where(Message.session_id == session_row.session_id)
        ).all()
        assert [(m.role, m.content) for m in rows] == [("user", "你好")]


# —— GET /api/chat/<session_id>/messages ——


def test_chat_history_endpoint(agent_client, token):
    first = agent_client.post("/api/chat", json={"message": "第一问"}, headers=auth(token))
    sid = first.get_json()["session_id"]
    agent_client.post(
        "/api/chat", json={"session_id": sid, "message": "第二问"}, headers=auth(token)
    )

    response = agent_client.get(f"/api/chat/{sid}/messages", headers=auth(token))
    assert response.status_code == 200
    rows = response.get_json()
    assert len(rows) == 4  # 2 user + 2 assistant
    assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
    assert [row["content"] for row in rows] == [
        "第一问",
        "收到：第一问",
        "第二问",
        "收到：第二问",
    ]
    # created_at 是合法的 ISO 8601 字符串，整体按时间升序
    assert all(set(row) == {"role", "content", "created_at"} for row in rows)
    for row in rows:
        datetime.fromisoformat(row["created_at"])
    assert rows == sorted(rows, key=lambda row: row["created_at"])


def test_chat_messages_unknown_session_404(agent_client, token):
    response = agent_client.get("/api/chat/no-such-session/messages", headers=auth(token))
    assert response.status_code == 404
    assert response.get_json() == {"error": "not_found", "message": "会话不存在"}


# —— build_messages（纯函数，单元测试）——


def test_build_messages_empty_history():
    assert build_messages([], "你好") == [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "你好"},
    ]


def test_build_messages_filters_tool_roles():
    history = [
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": "回答"},
        {"role": "tool", "content": "工具结果"},
    ]
    messages = build_messages(history, "下一个问题")
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[-1] == {"role": "user", "content": "下一个问题"}


def test_build_messages_keeps_only_recent_max_history():
    history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(60)
    ]
    messages = build_messages(history, "新消息")
    assert len(messages) == MAX_HISTORY + 2  # system + 最近 40 条历史 + 新消息
    assert messages[1]["content"] == "m20"  # 最旧的 20 条被截掉
    assert messages[-2]["content"] == "m59"
    assert messages[-1] == {"role": "user", "content": "新消息"}


def test_chat_session_model_override_drives_llm_call(agent_client, agent_deepseek, token):
    """会话级覆盖：PATCH 后 LLM 调用带 model/effort；新会话回退。"""
    # 注入的 fake 接受 session_override（记录收到的值）
    first = agent_client.post("/api/chat", json={"message": "第一问"}, headers=auth(token))
    assert first.status_code == 200
    sid = first.get_json()["session_id"]
    agent_deepseek.overrides.clear()

    # 无覆盖时 override 为 None（回退全局）
    r = agent_client.post(
        "/api/chat", json={"session_id": sid, "message": "第二问"}, headers=auth(token)
    )
    assert r.status_code == 200
    assert agent_deepseek.overrides[-1] in (None, {"model": None, "reasoning_effort": None})

    # 设置覆盖
    r = agent_client.patch(
        f"/api/chat/{sid}/model-config",
        json={"model": "deepseek-v4-pro", "reasoning_effort": "max"},
        headers=auth(token),
    )
    assert r.status_code == 200, r.get_json()
    agent_deepseek.overrides.clear()
    agent_client.post(
        "/api/chat", json={"session_id": sid, "message": "第三问"}, headers=auth(token)
    )
    assert agent_deepseek.overrides[-1] == {"model": "deepseek-v4-pro", "reasoning_effort": "max"}

    # GET 返回生效配置（覆盖 + 回显）
    r = agent_client.get(f"/api/chat/{sid}/model-config", headers=auth(token))
    assert r.status_code == 200
    body = r.get_json()
    assert (
        body["model_override"] == "deepseek-v4-pro" and body["reasoning_effort_override"] == "max"
    )

    # 清除覆盖（null）→ 回退
    r = agent_client.patch(
        f"/api/chat/{sid}/model-config",
        json={"model": None, "reasoning_effort": None},
        headers=auth(token),
    )
    assert r.status_code == 200
    agent_deepseek.overrides.clear()
    agent_client.post(
        "/api/chat", json={"session_id": sid, "message": "第四问"}, headers=auth(token)
    )
    assert agent_deepseek.overrides[-1] in (None, {"model": None, "reasoning_effort": None})


def test_chat_model_override_requires_ownership(agent_client, agent_deepseek, token_a, token_b):
    """别人的会话不能改覆盖。"""
    resp = agent_client.post("/api/chat", json={"message": "hi"}, headers=auth(token_a))
    sid = resp.get_json()["session_id"]
    r = agent_client.patch(
        f"/api/chat/{sid}/model-config", json={"model": "x"}, headers=auth(token_b)
    )
    assert r.status_code == 404
