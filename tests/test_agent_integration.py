"""跨三个后端的端到端集成测试（一条用例走完整条链）。

全链路真跑：Hub Server（conftest.live_server，随机端口）+ Tool Bridge（随机端口，
指向Hub Server）+ agent 服务（Flask test client），只有 DeepSeek 用假实现
（纯内存 fake，记录每次收到的 messages，不发任何真实网络请求）。

流程：注册登录（Hub Server）→ 透传鉴权 → 两轮聊天（上下文连贯）→ 简历 agent
触发 save_resume（经Tool Bridge落到Hub Server）→ 简历列表/详情 → 删除 → 历史只存
最终问答 → 用户隔离。

说明：agent 服务没有 /api/auth/me 路由——它的透传鉴权是 before_request
拿请求头令牌去Hub Server GET /api/auth/me 换用户信息。带真实令牌的 agent 请求
成功、无令牌 401，即为"经 agent 用真实Hub Server完成鉴权"的证明；用例同时直接
调一次 agent 所配 HUB_SERVER_URL 的 /api/auth/me，核对 agent 实际拿到的身份。
"""

import threading

import pytest
import requests
from agent_runtime.app import create_app
from agent_runtime.resume_agent import SYSTEM_PROMPT as RESUME_SYSTEM_PROMPT
from tool_bridge.app import create_app as create_client_app
from werkzeug.serving import make_server

from tests.conftest import login, register


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def _make_deepseek_fake():
    """纯内存 fake：聊天调用回声回复，简历调用按脚本出牌；记录每次入参。

    - /api/chat 端点不带 tools 调用 → 回声最后一条用户消息；
    - /api/resume/chat 经 resume_agent.run 带 tools 调用 → 从脚本弹出
      (content, tool_calls)，脚本空了 IndexError 直接暴露用例自身的问题。
    任何分支都不做网络 I/O。
    """
    seen = []
    script = []

    def fake(messages, tools=None, temperature=0.3):
        seen.append(list(messages))
        if tools is None:
            return "回复：" + messages[-1]["content"], []
        return script.pop(0)

    fake.seen = seen
    fake.script = script
    return fake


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
def agent_deepseek():
    """覆盖 conftest 的默认 None：本文件的用例统一用上面的纯内存 fake。"""
    return _make_deepseek_fake()


@pytest.fixture
def agent_app_with_p2(monkeypatch, live_server, agent_database_url, second_server, agent_deepseek):
    """agent 服务指向真跑起来的Tool Bridge（背后是Hub Server），DeepSeek 用脚本化 fake。"""
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    return create_app(mcp_url=second_server, deepseek=agent_deepseek)


def test_full_flow_register_chat_save_resume(agent_app_with_p2, agent_deepseek, client):
    """注册 → 聊天（上下文连贯）→ 简历 agent 存简历 → 查/删 → 用户隔离。"""
    agent_client = agent_app_with_p2.test_client()

    # —— 1. 注册 + 登录走Hub Server；agent 透传鉴权 ——
    register(client, "alice")
    alice = login(client, "alice")["access_token"]

    # agent 没有自己的 /api/auth/me 路由；它对每个请求都拿令牌去Hub Server
    # GET /api/auth/me。先直接核对该端点给出的身份（agent 拿到的就是它）：
    me = requests.get(
        f"{agent_app_with_p2.config['HUB_SERVER_URL']}/api/auth/me", headers=auth(alice)
    )
    assert me.status_code == 200
    assert me.json() == {"id": 1, "username": "alice", "role": "admin"}

    # 无令牌 → 401；带真实令牌 → 通过透传鉴权走到业务端点（此时列表为空）
    no_token = agent_client.get("/api/resume/list")
    assert no_token.status_code == 401
    assert no_token.get_json() == {"error": "unauthorized"}
    empty = agent_client.get("/api/resume/list", headers=auth(alice))
    assert empty.status_code == 200
    assert empty.get_json() == {"success": True, "data": []}

    # —— 2. 两轮聊天，上下文连贯 ——
    first = agent_client.post("/api/chat", json={"message": "我叫张三。"}, headers=auth(alice))
    assert first.status_code == 200
    first_body = first.get_json()
    chat_sid = first_body["session_id"]
    first_reply = first_body["reply"]
    assert first_reply == "回复：我叫张三。"

    second = agent_client.post(
        "/api/chat", json={"session_id": chat_sid, "message": "我叫什么名字？"}, headers=auth(alice)
    )
    assert second.status_code == 200
    assert second.get_json() == {"session_id": chat_sid, "reply": "回复：我叫什么名字？"}

    # fake 记录的第二次调用带着第一轮的 user + assistant 消息（上下文连贯）
    second_call = agent_deepseek.seen[1]
    assert {"role": "user", "content": "我叫张三。"} in second_call
    assert {"role": "assistant", "content": first_reply} in second_call
    assert second_call[-1] == {"role": "user", "content": "我叫什么名字？"}

    # —— 3. 简历 agent：save_resume 经Tool Bridge落进Hub Server ——
    resume_content = "# 张三的简历\n\n- 姓名：张三\n- 期望职位：后端工程师"
    agent_deepseek.script.append(
        (
            "好的，我来保存。",
            [
                {
                    "name": "save_resume",
                    "arguments": {"title": "张三的简历", "content": resume_content},
                    "id": "call-1",
                }
            ],
        )
    )
    agent_deepseek.script.append(("已保存，可在左侧列表查看。", []))

    saved = agent_client.post(
        "/api/resume/chat", json={"message": "帮我把这份简历存起来"}, headers=auth(alice)
    )
    assert saved.status_code == 200
    saved_body = saved.get_json()
    resume_sid = saved_body["session_id"]
    assert saved_body["reply"] == "已保存，可在左侧列表查看。"

    # 简历端点用的是简历人设；最后一轮 LLM 调用看到了 save_resume 的工具结果
    # （工具结果经 Tool Bridge → Hub Server 真实往返后回填进上下文）
    assert agent_deepseek.seen[2][0] == {"role": "system", "content": RESUME_SYSTEM_PROMPT}
    tool_round = agent_deepseek.seen[3]
    assert tool_round[-1]["role"] == "tool"
    assert "张三的简历" in tool_round[-1]["content"]

    # —— 4. 简历列表与详情（agent → Tool Bridge → Hub Server）——
    listed = agent_client.get("/api/resume/list", headers=auth(alice))
    assert listed.status_code == 200
    listed_body = listed.get_json()
    assert listed_body["success"] is True
    assert [r["title"] for r in listed_body["data"]] == ["张三的简历"]
    resume_id = listed_body["data"][0]["id"]

    got = agent_client.get(f"/api/resume/{resume_id}", headers=auth(alice))
    assert got.status_code == 200
    got_body = got.get_json()
    assert got_body["success"] is True
    assert got_body["data"]["title"] == "张三的简历"
    assert got_body["data"]["content"] == resume_content

    # 简历还在时，后注册的普通用户 bob 就已经看不到它
    register(client, "bob")
    bob = login(client, "bob")["access_token"]
    bob_list = agent_client.get("/api/resume/list", headers=auth(bob))
    assert bob_list.status_code == 200
    assert bob_list.get_json() == {"success": True, "data": []}

    # —— 5. 简历会话历史只存最终问答（无工具中间消息）——
    history = agent_client.get(f"/api/resume/chat/{resume_sid}/messages", headers=auth(alice))
    assert history.status_code == 200
    rows = history.get_json()
    assert [(row["role"], row["content"]) for row in rows] == [
        ("user", "帮我把这份简历存起来"),
        ("assistant", "已保存，可在左侧列表查看。"),
    ]

    # —— 6. 删除简历 → 列表为空、详情报不存在 ——
    deleted = agent_client.delete(f"/api/resume/{resume_id}", headers=auth(alice))
    assert deleted.status_code == 200
    assert deleted.get_json()["success"] is True

    listed_after = agent_client.get("/api/resume/list", headers=auth(alice))
    assert listed_after.status_code == 200
    assert listed_after.get_json() == {"success": True, "data": []}

    gone = agent_client.get(f"/api/resume/{resume_id}", headers=auth(alice))
    assert gone.status_code == 200
    gone_body = gone.get_json()
    assert gone_body["success"] is False
    assert "不存在" in gone_body["error"]

    # —— 7. 用户隔离：bob 的列表为空，也不能用 alice 的聊天会话 ——
    assert agent_client.get("/api/resume/list", headers=auth(bob)).get_json() == {
        "success": True,
        "data": [],
    }
    hijack = agent_client.post(
        "/api/chat", json={"session_id": chat_sid, "message": "bob 的消息"}, headers=auth(bob)
    )
    assert hijack.status_code == 404
    assert hijack.get_json() == {"error": "not_found", "message": "会话不存在"}
