import json

from tests.conftest import bearer, login, register

ACCEPT = {"Accept": "application/json, text/event-stream"}


def rpc(client, tokens, method, params=None, msg_id=1, extra_headers=None):
    body = {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}
    headers = {**ACCEPT, **bearer(tokens), **(extra_headers or {})}
    return client.post(
        "/mcp", data=json.dumps(body), content_type="application/json", headers=headers
    )


def two_users(client):
    register(client, "alice")
    register(client, "bob")
    return login(client, "alice"), login(client, "bob")


def test_initialize_lists_capabilities(client):
    alice, _ = two_users(client)
    response = rpc(
        client,
        alice,
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    )
    result = response.get_json()["result"]
    assert result["protocolVersion"] == "2025-03-26"
    assert result["capabilities"] == {"tools": {}}
    assert result["serverInfo"]["name"] == "hub-server"

    # 不认识的协议版本时回落到服务端支持的最新版本
    unknown = rpc(client, alice, "initialize", {"protocolVersion": "1999-01-01"}, msg_id=2)
    assert unknown.get_json()["result"]["protocolVersion"] == "2025-06-18"


def test_tools_list_matches_registry(client):
    alice, _ = two_users(client)
    listed = rpc(client, alice, "tools/list").get_json()["result"]["tools"]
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
    assert listed[3]["inputSchema"]["required"] == ["a", "b"]
    assert listed[4]["inputSchema"]["required"] == ["title", "content"]
    assert rpc(client, alice, "tools/list", {"cursor": "anything"}).get_json()["result"] == {
        "tools": []
    }


def test_tools_call_returns_text_content(client):
    alice, _ = two_users(client)
    result = rpc(
        client, alice, "tools/call", {"name": "add", "arguments": {"a": 1, "b": 2}}
    ).get_json()["result"]
    assert result == {"content": [{"type": "text", "text": "3"}], "isError": False}


def test_orders_are_isolated_between_users(client):
    alice, bob = two_users(client)
    created = rpc(
        client, alice, "tools/call", {"name": "create_order", "arguments": {"amount": 9.9}}
    )
    assert (
        json.loads(created.get_json()["result"]["content"][0]["text"])["owner_id"]
        == alice["user"]["id"]
    )

    def call(tokens, name, arguments):
        result = rpc(
            client, tokens, "tools/call", {"name": name, "arguments": arguments}
        ).get_json()["result"]
        text = result["content"][0]["text"]
        return result["isError"], text if result["isError"] else json.loads(text)

    # bob 看不到 alice 的订单，错误信息与"订单根本不存在"时一致
    is_error, text = call(bob, "query_order", {"order_id": 1})
    assert is_error and text == "订单不存在: 1"
    assert call(bob, "list_orders", {}) == (False, [])

    # alice 是第一个注册的用户，即管理员，能看到所有订单
    assert call(bob, "create_order", {"amount": 50, "status": "paid"})[1]["id"] == 2
    is_error, orders = call(alice, "list_orders", {"status": "paid"})
    assert not is_error and [o["id"] for o in orders] == [2]

    # 业务校验失败也走 isError
    assert call(alice, "create_order", {"amount": -1})[0] is True
    assert call(alice, "create_order", {"amount": 1, "status": "bogus"})[0] is True


def test_tool_result_can_be_json_or_plain_text(client):
    alice, _ = two_users(client)
    for arguments, expected in [({"a": 1.5, "b": 1}, "2.5"), ({"a": 1e30, "b": 0}, "1e+30")]:
        result = rpc(
            client, alice, "tools/call", {"name": "add", "arguments": arguments}
        ).get_json()["result"]
        assert result["content"][0]["text"] == expected


def test_sse_response_when_json_is_not_accepted(client):
    alice, _ = two_users(client)
    response = rpc(
        client,
        alice,
        "tools/call",
        {"name": "add", "arguments": {"a": 1, "b": 2}},
        extra_headers={"Accept": "text/event-stream"},
    )
    assert response.mimetype == "text/event-stream"
    assert (
        response.data.decode()
        == 'event: message\ndata: {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "3"}], "isError": false}}\n\n'
    )


def test_protocol_level_errors(client):
    alice, _ = two_users(client)
    unknown = rpc(client, alice, "no/such_method").get_json()
    assert unknown["error"]["code"] == -32601 and unknown["id"] == 1

    bad_arguments = rpc(
        client, alice, "tools/call", {"name": "add", "arguments": [1, 2]}
    ).get_json()
    assert bad_arguments["error"]["code"] == -32602

    headers = {**ACCEPT, **bearer(alice)}
    malformed = client.post(
        "/mcp", data="{not json", content_type="application/json", headers=headers
    )
    assert malformed.status_code == 400 and malformed.get_json()["error"]["code"] == -32700
    for body in ("[1, 2]", '{"jsonrpc":"2.0","id":1}', '{"jsonrpc":"2.0","id":1,"method":5}'):
        response = client.post("/mcp", data=body, content_type="application/json", headers=headers)
        assert response.status_code == 400 and response.get_json()["error"]["code"] == -32600


def test_notification_gets_no_body(client):
    alice, _ = two_users(client)
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers={**ACCEPT, **bearer(alice)},
    )
    assert response.status_code == 202 and response.data == b""


def test_get_and_delete_are_not_supported(client):
    alice, _ = two_users(client)
    for method in ("GET", "DELETE"):
        assert (
            client.open("/mcp", method=method, headers={**ACCEPT, **bearer(alice)}).status_code
            == 405
        )
