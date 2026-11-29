"""Tool Bridge通过网络调用真实运行的Hub Server。"""

import json

import pytest
from tool_bridge import call as cli
from tool_bridge.app import create_app as create_client_app
from tool_bridge.client import McpCallError, McpClient

from tests.conftest import PASSWORD, bearer, login, register

DEAD_URL = "http://127.0.0.1:1/mcp"  # 没有服务在监听的端口


@pytest.fixture
def mcp(live_server):
    return McpClient(live_server + "/mcp")


def test_list_and_call_tools_over_mcp(mcp, client):
    register(client, "alice")
    alice = login(client, "alice")

    tools = mcp.list_tools(alice["access_token"])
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

    created = mcp.call_tool("create_order", {"amount": 9.9}, alice["access_token"])
    assert not created.is_error
    assert created.data == {
        "id": 1,
        "owner_id": 1,
        "amount": 9.9,
        "status": "pending",
        "created_at": created.data["created_at"],
    }

    missing = mcp.call_tool("query_order", {"order_id": 999}, alice["access_token"])
    assert missing.is_error and missing.text == "订单不存在: 999"

    added = mcp.call_tool("add", {"a": 1.5, "b": 2}, alice["access_token"])
    assert (added.text, added.data) == ("3.5", 3.5)


@pytest.mark.parametrize(
    "token,kind",
    [
        (None, "auth"),  # 没带令牌
        ("garbage", "auth"),  # 令牌无效
    ],
)
def test_auth_failures_are_classified(mcp, token, kind):
    for call in (
        lambda: mcp.list_tools(token),
        lambda: mcp.call_tool("add", {"a": 1, "b": 2}, token),
    ):
        with pytest.raises(McpCallError) as info:
            call()
        assert info.value.kind == "auth"
        assert "认证" in str(info.value)


def test_network_failures_are_classified():
    with pytest.raises(McpCallError) as info:
        McpClient(DEAD_URL).list_tools("whatever")
    assert info.value.kind == "network"


@pytest.fixture
def api(live_server):
    """Tool Bridge的 Flask 服务，指向正在运行的Hub Server。"""
    return create_client_app(live_server + "/mcp").test_client()


def two_users(client):
    register(client, "alice")
    register(client, "bob")
    return login(client, "alice"), login(client, "bob")


def test_project_two_requires_token(api):
    assert api.get("/health").status_code == 200
    for path in ("/api/tools",):
        response = api.get(path)
        assert response.status_code == 401 and response.get_json()["error"] == "unauthorized"


def test_project_two_calls_on_behalf_of_user(api, client):
    alice, bob = two_users(client)

    listed = api.get("/api/tools", headers=bearer(alice)).get_json()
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

    created = api.post("/api/tools/create_order/call", json={"amount": 100}, headers=bearer(alice))
    assert created.status_code == 200
    assert created.get_json() == {
        "tool": "create_order",
        "success": True,
        "data": created.get_json()["data"],
    }
    order_id = created.get_json()["data"]["id"]

    # 同一个接口，换成 bob 的令牌就查不到 alice 的订单：身份由Hub Server根据令牌识别
    forbidden = api.post(
        "/api/tools/query_order/call", json={"order_id": order_id}, headers=bearer(bob)
    )
    assert forbidden.status_code == 200
    assert forbidden.get_json()["success"] is False
    assert forbidden.get_json()["error"] == f"订单不存在: {order_id}"

    # 不带请求体等同于空参数
    assert api.post("/api/tools/list_orders/call", headers=bearer(bob)).get_json()["data"] == []
    assert (
        api.post("/api/tools/list_orders/call", json=[1, 2], headers=bearer(bob)).status_code == 400
    )


def test_project_two_maps_mcp_errors_to_http(api, client):
    register(client, "alice")
    alice = login(client, "alice")

    bad_token = api.get("/api/tools", headers={"Authorization": "Bearer garbage"})
    assert bad_token.status_code == 401 and bad_token.get_json()["error"] == "unauthorized"

    down = create_client_app(DEAD_URL).test_client()
    unreachable = down.get("/api/tools", headers=bearer(alice))
    assert unreachable.status_code == 502 and unreachable.get_json()["error"] == "mcp_unavailable"


def test_sync_wrapper_refuses_to_run_inside_event_loop(mcp, client):
    import asyncio

    register(client, "alice")
    alice = login(client, "alice")

    async def inside_loop():
        mcp.list_tools(alice["access_token"])  # 在事件循环所在线程里调用同步方法

    with pytest.raises(RuntimeError):
        asyncio.run(inside_loop())
    # 异步接口本身可用
    assert [t.name for t in asyncio.run(mcp.alist_tools(alice["access_token"]))][:1] == [
        "create_order"
    ]


def test_command_line(live_server, client, monkeypatch, tmp_path, capsys):
    credentials = tmp_path / "credentials.json"
    monkeypatch.setenv("TOOL_BRIDGE_CREDENTIALS", str(credentials))
    monkeypatch.setattr(cli.getpass, "getpass", lambda *a, **k: PASSWORD)
    server = ["--server", live_server + "/mcp"]

    not_logged_in = cli.main(server + ["tools"])
    assert not_logged_in == 1 and "尚未登录" in capsys.readouterr().err

    assert cli.main(server + ["register", "alice"]) == 0
    assert cli.main(server + ["login", "alice"]) == 0
    assert json.loads(credentials.read_text())["user"]["role"] == "admin"
    assert cli.main(server + ["logout"]) == 0
    assert not credentials.exists()

    assert cli.main(server + ["login", "alice"]) == 0
    assert cli.main(server + ["call", "create_order", "amount=99.5", "status=paid"]) == 0
    assert cli.main(server + ["call", "query_order", "--json", '{"order_id": 1}']) == 0
    out = capsys.readouterr().out
    assert '"status": "paid"' in out and '"amount": 99.5' in out

    assert cli.main(server + ["tools"]) == 0
    assert "create_order(amount, status?)" in capsys.readouterr().out

    failed = cli.main(server + ["call", "query_order", "order_id=999"])
    assert failed == 1 and "订单不存在" in capsys.readouterr().out

    # 本地 access token 失效时自动用 refresh token 续期
    saved = json.loads(credentials.read_text())
    saved["access_token"] = "expired.token.value"
    credentials.write_text(json.dumps(saved))
    assert cli.main(server + ["call", "list_orders"]) == 0
    assert json.loads(credentials.read_text())["access_token"] != "expired.token.value"

    assert cli.main(server + ["call", "list_orders", "status"]) == 1  # 参数格式不对
    assert "key=value" in capsys.readouterr().err
    unreachable = cli.main(["--server", DEAD_URL, "call", "list_orders"])
    assert unreachable == 1
