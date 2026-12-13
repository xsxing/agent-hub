"""跨三个后端的端到端集成测试（一条用例走完整条链）。"""

import pytest
from agent_runtime.app import create_app
from agent_runtime.framework.llm import FakeGateway
from agent_runtime.framework.presets.resume import SYSTEM_PROMPT as RESUME_SYSTEM_PROMPT
from agent_runtime.prompt_security import SECURITY_POLICY_HEADING
from asgi_lifespan import LifespanManager
from tool_bridge.app import create_app as create_client_app

from tests.asgi_utils import async_client
from tests.asgi_utils import live_server as run_live_server
from tests.conftest import login, register


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def second_server(live_server):
    with run_live_server(create_client_app(live_server + "/mcp")) as base_url:
        yield base_url


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
def agent_app_with_p2(monkeypatch, live_server, agent_database_url, second_server, agent_gateway):
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    return create_app(mcp_url=second_server, llm_gateway=agent_gateway)


@pytest.fixture
async def agent_client_with_p2(agent_app_with_p2):
    async with LifespanManager(agent_app_with_p2):
        async with async_client(agent_app_with_p2) as client:
            yield client


async def test_full_flow_register_chat_save_resume(
    agent_client_with_p2, agent_app_with_p2, agent_gateway, client
):
    await register(client, "alice")
    alice = (await login(client, "alice"))["access_token"]

    me = await client.get("/api/auth/me", headers=auth(alice))
    assert me.status_code == 200
    assert me.json() == {"id": 1, "username": "alice", "role": "admin"}

    no_token = await agent_client_with_p2.get("/api/resume/list")
    assert no_token.status_code == 401
    assert no_token.json()["detail"]["code"] == "unauthorized"
    empty = await agent_client_with_p2.get("/api/resume/list", headers=auth(alice))
    assert empty.status_code == 200
    assert empty.json() == {"success": True, "data": []}

    agent_gateway.script.append(("回复：我叫张三。", []))
    first = await agent_client_with_p2.post(
        "/api/agents/chat/chat", json={"message": "我叫张三。"}, headers=auth(alice)
    )
    assert first.status_code == 200
    first_body = first.json()
    chat_sid = first_body["session_id"]
    first_reply = first_body["reply"]
    assert first_reply == "回复：我叫张三。"

    agent_gateway.script.append(("回复：我叫什么名字？", []))
    second = await agent_client_with_p2.post(
        "/api/agents/chat/chat",
        json={"session_id": chat_sid, "message": "我叫什么名字？"},
        headers=auth(alice),
    )
    assert second.status_code == 200
    second_body = second.json()
    assert second_body["session_id"] == chat_sid
    assert second_body["status"] == "completed"
    assert second_body["reply"] == "回复：我叫什么名字？"

    second_call = agent_gateway.seen[1]["messages"]
    assert {"role": "user", "content": "我叫张三。"} in second_call
    assert {"role": "assistant", "content": first_reply} in second_call
    assert second_call[-1] == {"role": "user", "content": "我叫什么名字？"}

    resume_content = "# 张三的简历\n\n- 姓名：张三\n- 期望职位：后端工程师"
    agent_gateway.script.append(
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
    agent_gateway.script.append(("已保存，可在左侧列表查看。", []))

    saved = await agent_client_with_p2.post(
        "/api/agents/resume/chat",
        json={"message": "帮我把这份简历存起来"},
        headers=auth(alice),
    )
    assert saved.status_code == 200
    saved_body = saved.json()
    resume_sid = saved_body["session_id"]
    assert saved_body["status"] == "requires_approval"
    approval_id = saved_body["approval"]["id"]

    decided = await agent_client_with_p2.post(
        f"/api/agents/resume/chat/{resume_sid}/approvals/{approval_id}",
        json={"decision": "approve"},
        headers=auth(alice),
    )
    assert decided.status_code == 200, decided.text
    decided_body = decided.json()
    assert decided_body["status"] == "completed"
    assert decided_body["reply"] == "已保存，可在左侧列表查看。"

    system_message = agent_gateway.seen[2]["messages"][0]
    assert system_message["role"] == "system"
    assert system_message["content"].startswith(RESUME_SYSTEM_PROMPT)
    assert SECURITY_POLICY_HEADING in system_message["content"]
    tool_round = agent_gateway.seen[3]["messages"]
    assert tool_round[-1]["role"] == "tool"
    assert "张三的简历" in tool_round[-1]["content"]

    listed = await agent_client_with_p2.get("/api/resume/list", headers=auth(alice))
    assert listed.status_code == 200
    listed_body = listed.json()
    assert listed_body["success"] is True
    assert [r["title"] for r in listed_body["data"]] == ["张三的简历"]
    resume_id = listed_body["data"][0]["id"]

    got = await agent_client_with_p2.get(f"/api/resume/{resume_id}", headers=auth(alice))
    assert got.status_code == 200
    got_body = got.json()
    assert got_body["success"] is True
    assert got_body["data"]["title"] == "张三的简历"
    assert got_body["data"]["content"] == resume_content

    await register(client, "bob")
    bob = (await login(client, "bob"))["access_token"]
    bob_list = await agent_client_with_p2.get("/api/resume/list", headers=auth(bob))
    assert bob_list.status_code == 200
    assert bob_list.json() == {"success": True, "data": []}

    history = await agent_client_with_p2.get(
        f"/api/agents/resume/chat/{resume_sid}/messages", headers=auth(alice)
    )
    assert history.status_code == 200
    rows = history.json()
    assert [(row["role"], row["content"]) for row in rows] == [
        ("user", "帮我把这份简历存起来"),
        ("tool", "审批 save_resume：已批准"),
        ("assistant", "已保存，可在左侧列表查看。"),
    ]

    deleted = await agent_client_with_p2.delete(f"/api/resume/{resume_id}", headers=auth(alice))
    assert deleted.status_code == 200
    assert deleted.json()["success"] is True

    listed_after = await agent_client_with_p2.get("/api/resume/list", headers=auth(alice))
    assert listed_after.status_code == 200
    assert listed_after.json() == {"success": True, "data": []}

    gone = await agent_client_with_p2.get(f"/api/resume/{resume_id}", headers=auth(alice))
    assert gone.status_code == 200
    gone_body = gone.json()
    assert gone_body["success"] is False
    assert "不存在" in gone_body["error"]

    assert (await agent_client_with_p2.get("/api/resume/list", headers=auth(bob))).json() == {
        "success": True,
        "data": [],
    }
    hijack = await agent_client_with_p2.post(
        "/api/agents/chat/chat",
        json={"session_id": chat_sid, "message": "bob 的消息"},
        headers=auth(bob),
    )
    assert hijack.status_code == 404
    assert hijack.json()["detail"] == {"code": "not_found", "message": "会话不存在"}


async def test_legacy_routes_are_gone(agent_client_with_p2, client):
    await register(client, "legacy")
    token = (await login(client, "legacy"))["access_token"]
    headers = auth(token)

    for method, path in [
        ("post", "/api/chat"),
        ("post", "/api/resume/chat"),
        ("get", "/api/chat/any/messages"),
        ("get", "/api/resume/chat/any/messages"),
        ("get", "/api/chat/any/model-config"),
        ("get", "/api/resume/chat/any/model-config"),
    ]:
        response = await getattr(agent_client_with_p2, method)(path, headers=headers)
        assert response.status_code in (404, 405), (method, path, response.status_code)
