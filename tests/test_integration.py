"""Tool Bridge通过网络调用真实运行的Hub Server（两边都是 ASGI/异步实现）。"""

import asyncio
import json

import httpx
import pytest
from asgi_lifespan import LifespanManager
from tool_bridge import call as cli
from tool_bridge.app import create_app as create_client_app
from tool_bridge.client import McpCallError, McpClient

from tests.asgi_utils import async_client
from tests.conftest import PASSWORD, bearer

DEAD_URL = "http://127.0.0.1:1/mcp"  # 没有服务在监听的端口


def _register(base_url, username):
    return httpx.post(
        f"{base_url}/api/auth/register",
        json={"username": username, "password": PASSWORD},
        timeout=15,
    )


def _login(base_url, username):
    response = httpx.post(
        f"{base_url}/api/auth/login",
        json={"username": username, "password": PASSWORD},
        timeout=15,
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
async def mcp(live_server):
    client = McpClient(live_server + "/mcp")
    yield client
    await client.aclose()


async def test_list_and_call_tools_over_mcp(mcp, live_server):
    _register(live_server, "alice")
    alice = _login(live_server, "alice")

    tools = await mcp.alist_tools(alice["access_token"])
    assert [t.name for t in tools] == [
        "create_order",
        "list_orders",
        "query_order",
        "add",
        "save_resume",
        "list_resumes",
        "get_resume",
        "delete_resume",
    ]
    assert tools[0].description and tools[0].input_schema["required"] == ["amount"]

    created = await mcp.acall_tool("create_order", {"amount": 9.9}, alice["access_token"])
    assert not created.is_error
    assert created.data == {
        "id": 1,
        "owner_id": 1,
        "amount": 9.9,
        "status": "pending",
        "created_at": created.data["created_at"],
    }

    missing = await mcp.acall_tool("query_order", {"order_id": 999}, alice["access_token"])
    assert missing.is_error and missing.text == "订单不存在: 999"

    added = await mcp.acall_tool("add", {"a": 1.5, "b": 2}, alice["access_token"])
    assert (added.text, added.data) == ("3.5", 3.5)


@pytest.mark.parametrize(
    "token,kind",
    [
        (None, "auth"),  # 没带令牌
        ("garbage", "auth"),  # 令牌无效
    ],
)
async def test_auth_failures_are_classified(mcp, token, kind):
    with pytest.raises(McpCallError) as info:
        await mcp.alist_tools(token)
    assert info.value.kind == kind
    assert "认证" in str(info.value)

    with pytest.raises(McpCallError) as info:
        await mcp.acall_tool("add", {"a": 1, "b": 2}, token)
    assert info.value.kind == kind


async def test_network_failures_are_classified():
    with pytest.raises(McpCallError) as info:
        await McpClient(DEAD_URL).alist_tools("whatever")
    assert info.value.kind == "network"


@pytest.fixture
async def api(live_server):
    """Tool Bridge 的 FastAPI 应用，指向正在运行的 Hub Server。"""
    app = create_client_app(live_server + "/mcp")
    async with LifespanManager(app):
        async with async_client(app) as client:
            yield client


def two_users(base_url):
    _register(base_url, "alice")
    _register(base_url, "bob")
    return _login(base_url, "alice"), _login(base_url, "bob")


async def test_project_two_requires_token(api):
    health = await api.get("/health")
    assert health.status_code == 200
    assert {
        "entries",
        "max_sessions",
        "max_per_token",
        "acquire_timeout",
        "created",
        "hits",
        "misses",
        "evictions",
        "errors",
    } <= health.json()["pool"].keys()
    response = await api.get("/api/tools")
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthorized"


async def test_project_two_calls_on_behalf_of_user(api, live_server):
    alice, bob = two_users(live_server)

    listed = (await api.get("/api/tools", headers=bearer(alice))).json()
    assert [t["name"] for t in listed] == [
        "create_order",
        "list_orders",
        "query_order",
        "add",
        "save_resume",
        "list_resumes",
        "get_resume",
        "delete_resume",
    ]

    created = await api.post(
        "/api/tools/create_order/call", json={"amount": 100}, headers=bearer(alice)
    )
    assert created.status_code == 200
    body = created.json()
    assert body == {"tool": "create_order", "success": True, "data": body["data"]}
    order_id = body["data"]["id"]

    # 同一个接口，换成 bob 的令牌就查不到 alice 的订单：身份由Hub Server根据令牌识别
    forbidden = await api.post(
        "/api/tools/query_order/call", json={"order_id": order_id}, headers=bearer(bob)
    )
    assert forbidden.status_code == 200
    assert forbidden.json()["success"] is False
    assert forbidden.json()["error"] == f"订单不存在: {order_id}"

    # 不带请求体等同于空参数
    assert (await api.post("/api/tools/list_orders/call", headers=bearer(bob))).json()["data"] == []
    assert (
        await api.post("/api/tools/list_orders/call", json=[1, 2], headers=bearer(bob))
    ).status_code == 400


async def test_project_two_maps_mcp_errors_to_http(api, live_server):
    _register(live_server, "alice")
    alice = _login(live_server, "alice")

    bad_token = await api.get("/api/tools", headers={"Authorization": "Bearer garbage"})
    assert bad_token.status_code == 401
    assert bad_token.json()["detail"]["code"] == "unauthorized"

    down_app = create_client_app(DEAD_URL)
    async with LifespanManager(down_app):
        async with async_client(down_app) as down:
            unreachable = await down.get("/api/tools", headers=bearer(alice))
    assert unreachable.status_code == 502
    assert unreachable.json()["detail"]["code"] == "mcp_unavailable"


async def test_async_client_methods_are_usable(mcp, live_server):
    _register(live_server, "alice")
    alice = _login(live_server, "alice")
    assert [t.name for t in (await mcp.alist_tools(alice["access_token"]))][:1] == ["create_order"]


async def test_command_line(live_server, monkeypatch, tmp_path, capsys):
    credentials = tmp_path / "credentials.json"
    monkeypatch.setenv("TOOL_BRIDGE_CREDENTIALS", str(credentials))
    monkeypatch.setattr(cli.getpass, "getpass", lambda *a, **k: PASSWORD)
    server = ["--server", live_server + "/mcp"]

    async def run(*args):
        # CLI 子命令内部用 asyncio.run，放到线程里执行避免嵌套事件循环
        return await asyncio.to_thread(cli.main, server + list(args))

    not_logged_in = await run("tools")
    assert not_logged_in == 1 and "尚未登录" in capsys.readouterr().err

    assert await run("register", "alice") == 0
    assert await run("login", "alice") == 0
    assert json.loads(credentials.read_text())["user"]["role"] == "admin"
    assert await run("logout") == 0
    assert not credentials.exists()

    assert await run("login", "alice") == 0
    assert await run("call", "create_order", "amount=99.5", "status=paid") == 0
    assert await run("call", "query_order", "--json", '{"order_id": 1}') == 0
    out = capsys.readouterr().out
    assert '"status": "paid"' in out and '"amount": 99.5' in out

    assert await run("tools") == 0
    assert "create_order(amount, status?)" in capsys.readouterr().out

    failed = await run("call", "query_order", "order_id=999")
    assert failed == 1 and "订单不存在" in capsys.readouterr().out

    # 本地 access token 失效时自动用 refresh token 续期
    saved = json.loads(credentials.read_text())
    saved["access_token"] = "expired.token.value"
    credentials.write_text(json.dumps(saved))
    assert await run("call", "list_orders") == 0
    assert json.loads(credentials.read_text())["access_token"] != "expired.token.value"

    assert await run("call", "list_orders", "status") == 1  # 参数格式不对
    assert "key=value" in capsys.readouterr().err
    unreachable = await asyncio.to_thread(cli.main, ["--server", DEAD_URL, "call", "list_orders"])
    assert unreachable == 1
