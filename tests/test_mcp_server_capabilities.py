"""标准 MCP 服务端能力测试：Streamable HTTP、SSE、resources、prompts、进度与鉴权。

这些用例通过 uvicorn 真正运行 ``hub_server.asgi:app``（而不是 Flask test client），
用官方 MCP 客户端验证传输与协议行为；Flask 旧 ``/mcp`` blueprint 的兼容用例仍在
``tests/test_mcp_endpoint.py``。
"""

import asyncio
import json
import socket
import threading
import time
from contextlib import asynccontextmanager

import httpx2
import pytest
import uvicorn
from hub_server.mcp_app import create_asgi_app
from mcp.client import ClientSession
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

from tests.conftest import bearer, login, register

ACCEPT_BOTH = "application/json, text/event-stream"


@pytest.fixture
def asgi_server(app):
    """在后台线程启动 uvicorn，返回 http://127.0.0.1:<port>。"""
    asgi_app = create_asgi_app(app)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]

    config = uvicorn.Config(asgi_app, log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True, name=f"uvicorn-{port}"
    )
    thread.start()

    deadline = time.time() + 15
    while not server.started:
        if time.time() > deadline or not thread.is_alive():
            server.should_exit = True
            raise RuntimeError("uvicorn 未能启动")
        time.sleep(0.01)

    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        sock.close()


def two_users(client):
    register(client, "alice")
    register(client, "bob")
    return login(client, "alice"), login(client, "bob")


def run(coro):
    return asyncio.run(coro)


@asynccontextmanager
async def mcp_session(url: str, token: str | None):
    headers = {"Accept": ACCEPT_BOTH}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx2.AsyncClient(headers=headers, timeout=15, trust_env=False) as http:
        async with streamable_http_client(f"{url}/mcp", http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


def test_streamable_http_initialize_tools_and_call(asgi_server, client):
    alice, _ = two_users(client)

    async def scenario():
        async with mcp_session(asgi_server, alice["access_token"]) as session:
            result = await session.list_tools()
            assert [t.name for t in result.tools] == [
                "create_order",
                "list_orders",
                "query_order",
                "add",
                "save_resume",
                "list_resumes",
                "get_resume",
                "delete_resume",
            ]
            assert result.tools[0].input_schema == {
                "type": "object",
                "properties": {
                    "amount": {"type": "number"},
                    "status": {"type": "string"},
                },
                "required": ["amount"],
            }
            added = await session.call_tool("add", {"a": 1.5, "b": 2})
            assert added.is_error is False
            assert added.content[0].text == "3.5"

            created = await session.call_tool("create_order", {"amount": 9.9})
            assert created.is_error is False
            assert json.loads(created.content[0].text)["owner_id"] == alice["user"]["id"]

            missing = await session.call_tool("query_order", {"order_id": 999})
            assert missing.is_error is True
            assert missing.content[0].text == "订单不存在: 999"

    run(scenario())


def test_initialize_declares_all_capabilities(asgi_server, client):
    alice, _ = two_users(client)

    response = httpx2.post(
        f"{asgi_server}/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        },
        headers={"Accept": ACCEPT_BOTH, **bearer(alice)},
        timeout=15,
        trust_env=False,
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    payload = _first_jsonrpc(response.text)
    result = payload["result"]
    assert result["protocolVersion"] == "2025-03-26"
    assert result["serverInfo"]["name"] == "hub-server"
    assert set(result["capabilities"]) == {"tools", "resources", "prompts"}


def _first_jsonrpc(sse_text: str) -> dict:
    for line in sse_text.splitlines():
        if line.startswith("data: "):
            return json.loads(line[len("data: ") :])
    raise AssertionError(f"没有找到 JSON-RPC 数据行: {sse_text!r}")


def test_content_negotiation(asgi_server, client):
    alice, _ = two_users(client)
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    json_only = httpx2.post(
        f"{asgi_server}/mcp",
        json=body,
        headers={"Accept": "application/json", **bearer(alice)},
        timeout=15,
        trust_env=False,
    )
    assert json_only.status_code == 200
    assert json_only.headers["content-type"].startswith("application/json")
    assert json_only.json()["result"]["serverInfo"]["name"] == "hub-server"

    sse_only = httpx2.post(
        f"{asgi_server}/mcp",
        json=body,
        headers={"Accept": "text/event-stream", **bearer(alice)},
        timeout=15,
        trust_env=False,
    )
    assert sse_only.status_code == 200
    assert sse_only.headers["content-type"].startswith("text/event-stream")
    assert _first_jsonrpc(sse_only.text)["result"]["serverInfo"]["name"] == "hub-server"


def test_sse_transport(asgi_server, client):
    alice, _ = two_users(client)

    async def scenario():
        headers = {"Authorization": f"Bearer {alice['access_token']}"}
        async with sse_client(f"{asgi_server}/sse", headers=headers) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert tools.tools[0].name == "create_order"
                added = await session.call_tool("add", {"a": 2, "b": 3})
                assert added.content[0].text == "5"

    run(scenario())


def test_resources_permissions(asgi_server, client):
    alice, bob = two_users(client)

    async def scenario():
        async with mcp_session(asgi_server, alice["access_token"]) as session:
            created = await session.call_tool("create_order", {"amount": 9.9})
            order_id = json.loads(created.content[0].text)["id"]
            saved = await session.call_tool(
                "save_resume", {"title": "secret", "content": "绝密简历内容"}
            )
            resume_id = json.loads(saved.content[0].text)["id"]

            listed = await session.list_resources()
            uris = {str(item.uri) for item in listed.resources}
            assert {"agent-hub://health", "agent-hub://users/me"} <= uris
            assert f"agent-hub://orders/{order_id}" in uris
            assert f"agent-hub://resumes/{resume_id}" in uris

            templates = await session.list_resource_templates()
            assert {t.uri_template for t in templates.resource_templates} == {
                "agent-hub://orders/{id}",
                "agent-hub://resumes/{id}",
            }

            health = await session.read_resource("agent-hub://health")
            assert json.loads(health.contents[0].text)["tools"] == 8

            me = await session.read_resource("agent-hub://users/me")
            assert json.loads(me.contents[0].text) == {
                "id": alice["user"]["id"],
                "username": "alice",
                "role": "admin",
            }

            order = await session.read_resource(f"agent-hub://orders/{order_id}")
            assert json.loads(order.contents[0].text)["owner_id"] == alice["user"]["id"]

            resume = await session.read_resource(f"agent-hub://resumes/{resume_id}")
            assert json.loads(resume.contents[0].text)["content"] == "绝密简历内容"

        # bob 读 alice 的资源：必须报错且不泄漏内容
        async with mcp_session(asgi_server, bob["access_token"]) as bob_session:
            with pytest.raises(MCPError) as order_error:
                await bob_session.read_resource(f"agent-hub://orders/{order_id}")
            assert "amount" not in str(order_error.value)
            assert "9.9" not in str(order_error.value)

            with pytest.raises(MCPError) as resume_error:
                await bob_session.read_resource(f"agent-hub://resumes/{resume_id}")
            assert "绝密简历内容" not in str(resume_error.value)

    run(scenario())


def test_prompts(asgi_server, client):
    alice, _ = two_users(client)

    async def scenario():
        async with mcp_session(asgi_server, alice["access_token"]) as session:
            listed = await session.list_prompts()
            by_name = {p.name: p for p in listed.prompts}
            assert set(by_name) == {"summarize-orders", "improve-resume"}
            assert [a.name for a in by_name["summarize-orders"].arguments] == ["status"]
            assert [a.name for a in by_name["improve-resume"].arguments] == [
                "resume_id",
                "content",
            ]

            summary = await session.get_prompt("summarize-orders", {"status": "paid"})
            assert summary.messages[0].role == "user"
            assert "paid" in summary.messages[0].content.text

            improved = await session.get_prompt("improve-resume", {"content": "五年 Python 经验"})
            assert "五年 Python 经验" in improved.messages[0].content.text

            with pytest.raises(MCPError):
                await session.get_prompt("improve-resume", {})

    run(scenario())


def test_progress_notifications(asgi_server, client):
    alice, _ = two_users(client)

    async def scenario():
        seen: list[tuple[float, float | None]] = []

        async def on_progress(progress: float, total: float | None, message: str | None):
            seen.append((progress, total))

        async with mcp_session(asgi_server, alice["access_token"]) as session:
            result = await session.call_tool("add", {"a": 1, "b": 2}, progress_callback=on_progress)
            assert result.content[0].text == "3"
        assert len(seen) >= 2
        assert seen[0][0] == 0 and seen[-1][0] == 1
        assert all(total == 1 for _, total in seen)

    run(scenario())


def test_progress_not_sent_without_token(asgi_server, client):
    alice, _ = two_users(client)
    headers = {"Accept": ACCEPT_BOTH, **bearer(alice)}

    # 建立会话
    init = httpx2.post(
        f"{asgi_server}/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        },
        headers=headers,
        timeout=15,
        trust_env=False,
    )
    session_id = init.headers["mcp-session-id"]
    session_headers = {
        **headers,
        "Mcp-Session-Id": session_id,
        "MCP-Protocol-Version": "2025-03-26",
    }

    httpx2.post(
        f"{asgi_server}/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=session_headers,
        timeout=15,
        trust_env=False,
    )

    with_token = httpx2.post(
        f"{asgi_server}/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "add",
                "arguments": {"a": 1, "b": 2},
                "_meta": {"progressToken": "p-1"},
            },
        },
        headers=session_headers,
        timeout=15,
        trust_env=False,
    )
    assert "notifications/progress" in with_token.text

    without_token = httpx2.post(
        f"{asgi_server}/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "add", "arguments": {"a": 1, "b": 2}},
        },
        headers=session_headers,
        timeout=15,
        trust_env=False,
    )
    assert "notifications/progress" not in without_token.text


@pytest.mark.parametrize("path", ["/mcp", "/sse", "/messages/"])
def test_missing_token_returns_401(asgi_server, path):
    response = httpx2.post(f"{asgi_server}{path}", timeout=15, trust_env=False)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")
    if path == "/mcp":
        assert response.json()["error"]["code"] == -32001


def test_invalid_token_returns_401_without_echo(asgi_server):
    token = "garbage-token-value"
    response = httpx2.post(
        f"{asgi_server}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        headers={"Accept": ACCEPT_BOTH, "Authorization": f"Bearer {token}"},
        timeout=15,
        trust_env=False,
    )
    assert response.status_code == 401
    assert "www-authenticate" in response.headers
    assert token not in response.text


def test_flask_paths_still_work(asgi_server, client):
    register(client, "alice")
    alice = login(client, "alice")

    health = httpx2.get(f"{asgi_server}/health", timeout=15, trust_env=False)
    assert health.status_code == 200 and health.json() == {"status": "ok"}

    me = httpx2.get(
        f"{asgi_server}/api/auth/me", headers=bearer(alice), timeout=15, trust_env=False
    )
    assert me.status_code == 200
    assert me.json()["username"] == "alice"
