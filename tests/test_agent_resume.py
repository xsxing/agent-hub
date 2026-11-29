"""简历 agent 端点测试：POST /api/resume/chat、GET /api/resume/chat/<session_id>/messages。

DeepSeek 用脚本化 fake（覆盖 conftest 的 agent_deepseek）：按序弹出
(content, tool_calls) 并记录每次收到的 messages。真实链路用例把Tool Bridge也
真跑起来（随机端口），工具请求经Tool Bridge落到真Hub Server，全程不发真实外网请求。
"""

import json
import threading
from datetime import datetime

import pytest
from agent_runtime import resume_agent
from agent_runtime.app import create_app, verify_user
from agent_runtime.history import create_session
from agent_runtime.mcp_tools import ToolProxyError, call_mcp_tool
from agent_runtime.resume_agent import SYSTEM_PROMPT
from tool_bridge.app import create_app as create_client_app
from werkzeug.serving import make_server

from tests.conftest import login, register


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def agent_deepseek():
    """脚本化 fake：每次调用弹出 script 里下一个 (content, tool_calls)，记录入参。"""
    seen = []
    script = []

    def fake(messages, tools=None, temperature=0.3):
        seen.append(list(messages))
        return script.pop(0)

    fake.seen = seen
    fake.script = script
    return fake


@pytest.fixture
def token(client):
    register(client, "resumeuser")
    return login(client, "resumeuser")["access_token"]


@pytest.fixture
def token_a(client):
    register(client, "alice")
    return login(client, "alice")["access_token"]


@pytest.fixture
def token_b(client):
    register(client, "bob")
    return login(client, "bob")["access_token"]


def _serve(app):
    """照 conftest.live_server 的方式在随机端口把 Flask app 真跑起来。"""
    server = make_server("127.0.0.1", 0, app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.port}"
    server.shutdown()
    thread.join()


@pytest.fixture
def second_server(live_server):
    """Tool Bridge真跑起来，指向 live_server（Hub Server）。"""
    yield from _serve(create_client_app(live_server + "/mcp"))


@pytest.fixture
def agent_app_with_p2(monkeypatch, live_server, agent_database_url, second_server, agent_deepseek):
    """agent 服务指向真跑起来的Tool Bridge（背后是Hub Server），DeepSeek 用脚本化 fake。"""
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    return create_app(mcp_url=second_server, deepseek=agent_deepseek)


# —— 真实链路：agent 循环 → Tool Bridge → Hub Server ——


def test_resume_agent_calls_save_tool(agent_app_with_p2, agent_deepseek, second_server, token):
    """save_resume 经真实链路落进Hub Server；工具结果以 role=tool 回传给下一次 LLM 调用。"""
    content = "# 张三\n\n- 邮箱：zhangsan@example.com"
    agent_deepseek.script.append(
        (
            "好的，我来保存。",
            [
                {
                    "name": "save_resume",
                    "arguments": {"title": "张三的简历", "content": content},
                    "id": "call-1",
                }
            ],
        )
    )
    agent_deepseek.script.append(("已保存", []))

    client = agent_app_with_p2.test_client()
    response = client.post(
        "/api/resume/chat", json={"message": "帮我把这份简历存起来"}, headers=auth(token)
    )
    assert response.status_code == 200
    assert response.get_json()["reply"] == "已保存"

    # save_resume 被以正确参数调用过：简历真的存进了Hub Server，读得回来
    ok, listed = call_mcp_tool("list_resumes", {}, token, second_server)
    assert ok is True
    assert [r["title"] for r in listed] == ["张三的简历"]
    ok, saved = call_mcp_tool("get_resume", {"resume_id": listed[0]["id"]}, token, second_server)
    assert ok is True
    assert saved["content"] == content

    # 第二次 LLM 调用：assistant 工具消息（arguments 是 JSON 字符串）+ 对应 tool 结果
    assert agent_deepseek.seen[1][0]["content"] == SYSTEM_PROMPT  # 简历人设，不是聊天人设
    assert agent_deepseek.seen[1][-2] == {
        "role": "assistant",
        "content": "好的，我来保存。",
        "tool_calls": [
            {
                "id": "call-1",
                "type": "function",
                "function": {
                    "name": "save_resume",
                    "arguments": json.dumps(
                        {"title": "张三的简历", "content": content}, ensure_ascii=False
                    ),
                },
            }
        ],
    }
    tool_message = agent_deepseek.seen[1][-1]
    assert tool_message["role"] == "tool"
    assert tool_message["tool_call_id"] == "call-1"
    assert "张三的简历" in tool_message["content"]


# —— 工具循环行为（fake deepseek + 打桩 call_mcp_tool）——


def test_resume_agent_loop_cap(agent_client, agent_deepseek, token, monkeypatch):
    """模型每次都要求调工具：8 轮工具执行、9 次 LLM 调用后放弃，reply 含"未能完成"。"""
    tool_call = [{"name": "list_resumes", "arguments": {}, "id": "call-loop"}]
    for _ in range(9):
        agent_deepseek.script.append(("", tool_call))
    proxy_calls = []

    def fake_proxy(name, arguments, tok, mcp_url):
        proxy_calls.append(name)
        return True, []

    monkeypatch.setattr(resume_agent, "call_mcp_tool", fake_proxy)

    response = agent_client.post(
        "/api/resume/chat", json={"message": "帮我列简历"}, headers=auth(token)
    )
    assert response.status_code == 200
    assert "未能完成" in response.get_json()["reply"]
    assert len(agent_deepseek.seen) == 9  # 最多 9 次 LLM 调用
    assert len(proxy_calls) == 8  # 最多 8 轮工具执行


def test_resume_tool_business_failure_fed_back(agent_client, agent_deepseek, token, monkeypatch):
    """工具业务失败不抛出：错误文本作为 tool 消息回传，循环继续到最终回复。"""
    agent_deepseek.script.append(
        (
            "好的",
            [
                {
                    "name": "save_resume",
                    "arguments": {"title": "t", "content": "c"},
                    "id": "call-1",
                }
            ],
        )
    )
    agent_deepseek.script.append(("保存失败，请检查标题后重试。", []))

    def failing(name, arguments, tok, mcp_url):
        return False, "工具执行失败"

    monkeypatch.setattr(resume_agent, "call_mcp_tool", failing)

    response = agent_client.post(
        "/api/resume/chat", json={"message": "保存简历"}, headers=auth(token)
    )
    assert response.status_code == 200
    assert response.get_json()["reply"] == "保存失败，请检查标题后重试。"
    tool_message = agent_deepseek.seen[1][-1]
    assert tool_message == {"role": "tool", "tool_call_id": "call-1", "content": "工具执行失败"}


def test_resume_tool_proxy_error_502(agent_client, agent_deepseek, token, monkeypatch):
    """Tool Bridge不可达（ToolProxyError）→ 502 mcp_unavailable，且不再进行下一次 LLM 调用。"""
    agent_deepseek.script.append(
        (
            "",
            [
                {
                    "name": "list_resumes",
                    "arguments": {},
                    "id": "call-1",
                }
            ],
        )
    )

    def down(name, arguments, tok, mcp_url):
        raise ToolProxyError("工具服务不可达")

    monkeypatch.setattr(resume_agent, "call_mcp_tool", down)

    response = agent_client.post(
        "/api/resume/chat", json={"message": "列出简历"}, headers=auth(token)
    )
    assert response.status_code == 502
    assert response.get_json()["error"] == "mcp_unavailable"
    assert len(agent_deepseek.seen) == 1


def test_resume_content_and_tool_calls_continue(agent_client, agent_deepseek, token, monkeypatch):
    """content 与 tool_calls 同时出现：执行工具继续循环，content 保留在 assistant 消息里。"""
    agent_deepseek.script.append(
        (
            "我先看看您已有的简历。",
            [
                {
                    "name": "list_resumes",
                    "arguments": {},
                    "id": "call-1",
                }
            ],
        )
    )
    agent_deepseek.script.append(("您目前还没有保存过简历。", []))
    monkeypatch.setattr(resume_agent, "call_mcp_tool", lambda n, a, t, u: (True, []))

    response = agent_client.post(
        "/api/resume/chat", json={"message": "我有哪些简历？"}, headers=auth(token)
    )
    assert response.status_code == 200
    assert response.get_json()["reply"] == "您目前还没有保存过简历。"

    assistant_message = agent_deepseek.seen[1][-2]
    assert assistant_message["role"] == "assistant"
    assert assistant_message["content"] == "我先看看您已有的简历。"
    assert assistant_message["tool_calls"][0]["id"] == "call-1"
    assert agent_deepseek.seen[1][-1]["tool_call_id"] == "call-1"


def test_resume_unknown_tool_reported_to_llm(agent_client, agent_deepseek, token, monkeypatch):
    """模型点了不存在的工具：不发代理请求，错误文本作为 tool 消息回传让模型自纠。"""
    agent_deepseek.script.append(
        (
            "",
            [
                {
                    "name": "delete_all_resumes",
                    "arguments": {},
                    "id": "call-1",
                }
            ],
        )
    )
    agent_deepseek.script.append(("抱歉，我没有删除全部简历的工具。", []))

    def must_not_call(name, arguments, tok, mcp_url):
        raise AssertionError(f"不应调用工具代理: {name}")

    monkeypatch.setattr(resume_agent, "call_mcp_tool", must_not_call)

    response = agent_client.post(
        "/api/resume/chat", json={"message": "删光我的简历"}, headers=auth(token)
    )
    assert response.status_code == 200
    assert response.get_json()["reply"] == "抱歉，我没有删除全部简历的工具。"
    tool_message = agent_deepseek.seen[1][-1]
    assert tool_message["role"] == "tool"
    assert tool_message["content"] == "未知工具: delete_all_resumes"


def test_resume_bad_arguments_not_sent_to_proxy(agent_client, agent_deepseek, token, monkeypatch):
    """模型给的参数不是 JSON 对象：同样不发代理请求，tool 消息让模型自纠。"""
    agent_deepseek.script.append(
        (
            "",
            [
                {
                    "name": "save_resume",
                    "arguments": ["not", "a", "dict"],
                    "id": "call-1",
                }
            ],
        )
    )
    agent_deepseek.script.append(("参数有误，请换个说法。", []))

    def must_not_call(name, arguments, tok, mcp_url):
        raise AssertionError(f"不应调用工具代理: {name}")

    monkeypatch.setattr(resume_agent, "call_mcp_tool", must_not_call)

    response = agent_client.post(
        "/api/resume/chat", json={"message": "保存简历"}, headers=auth(token)
    )
    assert response.status_code == 200
    tool_message = agent_deepseek.seen[1][-1]
    assert tool_message["role"] == "tool"
    assert tool_message["content"] == "未知工具: save_resume"


def test_resume_history_stores_only_final_messages(
    agent_client, agent_deepseek, token, monkeypatch
):
    """history 只存最终 user/assistant 两条，工具中间消息不落库；接口形状同聊天历史。"""
    agent_deepseek.script.append(
        (
            "",
            [
                {
                    "name": "list_resumes",
                    "arguments": {},
                    "id": "call-1",
                }
            ],
        )
    )
    agent_deepseek.script.append(("您有一份简历：旧简历。", []))
    monkeypatch.setattr(
        resume_agent, "call_mcp_tool", lambda n, a, t, u: (True, [{"title": "旧简历"}])
    )

    first = agent_client.post(
        "/api/resume/chat", json={"message": "列出我的简历"}, headers=auth(token)
    )
    sid = first.get_json()["session_id"]

    response = agent_client.get(f"/api/resume/chat/{sid}/messages", headers=auth(token))
    assert response.status_code == 200
    rows = response.get_json()
    assert [(row["role"], row["content"]) for row in rows] == [
        ("user", "列出我的简历"),
        ("assistant", "您有一份简历：旧简历。"),
    ]
    assert all(set(row) == {"role", "content", "created_at"} for row in rows)
    for row in rows:
        datetime.fromisoformat(row["created_at"])


# —— REST 端点：校验、归属与种类隔离 ——


def test_resume_chat_requires_token_401(agent_client):
    response = agent_client.post("/api/resume/chat", json={"message": "你好"})
    assert response.status_code == 401
    assert response.get_json() == {"error": "unauthorized"}


def test_resume_chat_rest(agent_client, agent_deepseek, token):
    """POST /api/resume/chat 与 /api/chat 同形：{"session_id", "reply"}。"""
    agent_deepseek.script.append(("这是你的简历初稿，请补充工作经历。", []))
    response = agent_client.post(
        "/api/resume/chat", json={"message": "帮我写简历"}, headers=auth(token)
    )
    assert response.status_code == 200
    data = response.get_json()
    assert data["session_id"]
    assert data["reply"] == "这是你的简历初稿，请补充工作经历。"


def test_resume_chat_unknown_session_404(agent_client, agent_deepseek, token):
    response = agent_client.post(
        "/api/resume/chat",
        json={"session_id": "no-such-session", "message": "你好"},
        headers=auth(token),
    )
    assert response.status_code == 404
    assert response.get_json() == {"error": "not_found", "message": "会话不存在"}


def test_resume_chat_history_isolated(agent_client, agent_deepseek, token_a, token_b):
    """b 不能用 a 的简历会话发消息或读历史（404，不泄漏存在性），b 的消息不落库。"""
    agent_deepseek.script.append(("a 的简历", []))
    first = agent_client.post(
        "/api/resume/chat", json={"message": "a 的消息"}, headers=auth(token_a)
    )
    sid = first.get_json()["session_id"]

    hijack = agent_client.post(
        "/api/resume/chat",
        json={"session_id": sid, "message": "b 的消息"},
        headers=auth(token_b),
    )
    assert hijack.status_code == 404
    assert hijack.get_json() == {"error": "not_found", "message": "会话不存在"}

    history = agent_client.get(f"/api/resume/chat/{sid}/messages", headers=auth(token_a))
    assert all(row["content"] != "b 的消息" for row in history.get_json())
    assert (
        agent_client.get(f"/api/resume/chat/{sid}/messages", headers=auth(token_b)).status_code
        == 404
    )


def test_resume_rejects_chat_kind_session(agent_client, agent_app, token):
    """resume 端点只认 kind="resume" 的会话；chat 会话同样 404（归属+种类一起校验）。"""
    user_id = verify_user(token, agent_app.config["HUB_SERVER_URL"])["id"]
    with agent_app.app_context():
        chat_sid = create_session(user_id, "chat")

    post = agent_client.post(
        "/api/resume/chat",
        json={"session_id": chat_sid, "message": "写简历"},
        headers=auth(token),
    )
    assert post.status_code == 404
    assert post.get_json() == {"error": "not_found", "message": "会话不存在"}
    get = agent_client.get(f"/api/resume/chat/{chat_sid}/messages", headers=auth(token))
    assert get.status_code == 404


def test_resume_messages_unknown_session_404(agent_client, token):
    response = agent_client.get("/api/resume/chat/no-such-session/messages", headers=auth(token))
    assert response.status_code == 404
    assert response.get_json() == {"error": "not_found", "message": "会话不存在"}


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
def test_resume_chat_invalid_body_400(agent_client, token, payload):
    response = agent_client.post("/api/resume/chat", json=payload, headers=auth(token))
    assert response.status_code == 400
    data = response.get_json()
    assert data["error"] == "invalid_request"
    assert data["message"]


def test_resume_chat_missing_body_400(agent_client, token):
    response = agent_client.post("/api/resume/chat", headers=auth(token))
    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_request"


def test_resume_chat_response_includes_suggested_actions(agent_client, agent_deepseek, token):
    """/api/resume/chat 的响应带 suggested_actions：生成简历 → 保存/排版/润色建议。"""
    agent_deepseek.script.append(
        (
            "这是为您生成的简历：\n\n```markdown\n# 张三\n\n## 工作经历\n\n- 重构订单接口，QPS 提升 3 倍\n```\n\n请查看。",
            [],
        )
    )
    response = agent_client.post(
        "/api/resume/chat", json={"message": "帮我写份简历"}, headers=auth(token)
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["reply"].startswith("这是为您生成的简历")
    actions = body["suggested_actions"]
    names = [a["action"] for a in actions]
    assert names[0] == "save_resume" and "change_layout" in names
    assert all(a["label"] and a["message"] for a in actions)


def test_resume_chat_response_plain_reply_no_actions(agent_client, agent_deepseek, token):
    """/api/resume/chat 的响应带 suggested_actions：普通问答 → 空数组。"""
    agent_deepseek.script.append(("你好，请问想从哪里开始？", []))
    response = agent_client.post("/api/resume/chat", json={"message": "你好"}, headers=auth(token))
    assert response.status_code == 200
    assert response.get_json()["suggested_actions"] == []
