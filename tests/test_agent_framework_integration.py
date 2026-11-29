"""P0 集成：general agent 经Tool Bridge真实发现/执行Hub Server工具。"""

import threading

import pytest
from agent_runtime.app import create_app as create_agent_app
from tool_bridge.app import create_app as create_client_app
from werkzeug.serving import make_server

from tests.conftest import login, register


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def _serve(app):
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
    seen = []
    script = []

    def fake(messages, tools=None, temperature=0.3, session_override=None):
        seen.append({"messages": list(messages), "tools": tools})
        return script.pop(0)

    fake.seen = seen
    fake.script = script
    return fake


@pytest.fixture
def agent_client(monkeypatch, live_server, second_server, agent_database_url, agent_deepseek):
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("TOOL_BRIDGE_URL", second_server)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    app = create_agent_app(
        mcp_url=second_server, auth_url=live_server, deepseek=agent_deepseek
    )
    return app.test_client()


@pytest.fixture
def token(client):
    register(client, "generalagent")
    return login(client, "generalagent")["access_token"]


def test_general_agent_discovers_and_calls_real_tool(
    agent_client, agent_deepseek, token
):
    agent_deepseek.script.append(
        ("", [{"name": "create_order", "arguments": {"amount": 12.5}, "id": "c1"}])
    )
    agent_deepseek.script.append(("已下单", []))

    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "帮我下一单 12.5 元"},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body["reply"] == "已下单"
    sid = body["session_id"]

    # 第一次模型调用时，工具定义来自Tool Bridge真实发现的 MCP 工具
    tool_names = [item["function"]["name"] for item in agent_deepseek.seen[0]["tools"]]
    assert "create_order" in tool_names
    assert "delete_resume" not in tool_names

    events = agent_client.get(
        f"/api/agents/general/chat/{sid}/events", headers=auth(token)
    ).get_json()
    tool_results = [event for event in events if event["kind"] == "tool_result"]
    assert len(tool_results) == 1
    assert tool_results[0]["ok"] is True
    assert tool_results[0]["tool_name"] == "create_order"
