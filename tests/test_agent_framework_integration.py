"""P0 集成：general agent 经 Tool Bridge 真实发现/执行 Hub Server 工具。"""

import pytest
from agent_runtime.app import create_app as create_agent_app
from agent_runtime.framework.llm import FakeGateway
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
def agent_app(monkeypatch, live_server, second_server, agent_database_url, agent_gateway):
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("TOOL_BRIDGE_URL", second_server)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    return create_agent_app(mcp_url=second_server, auth_url=live_server, llm_gateway=agent_gateway)


@pytest.fixture
async def agent_client(agent_app):
    async with LifespanManager(agent_app):
        async with async_client(agent_app) as client:
            yield client


@pytest.fixture
async def token(client):
    await register(client, "generalagent")
    return (await login(client, "generalagent"))["access_token"]


async def test_general_agent_discovers_and_calls_real_tool(agent_client, agent_gateway, token):
    agent_gateway.script.append(
        ("", [{"name": "create_order", "arguments": {"amount": 12.5}, "id": "c1"}])
    )
    agent_gateway.script.append(("已下单", []))

    response = await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "帮我下一单 12.5 元"},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] == "已下单"
    sid = body["session_id"]

    tool_names = [item["function"]["name"] for item in agent_gateway.seen[0]["tools"]]
    assert "create_order" in tool_names
    assert "delete_resume" not in tool_names

    events = await agent_client.get(f"/api/agents/general/chat/{sid}/events", headers=auth(token))
    tool_results = [event for event in events.json() if event["kind"] == "tool_result"]
    assert len(tool_results) == 1
    assert tool_results[0]["ok"] is True
    assert tool_results[0]["tool_name"] == "create_order"
