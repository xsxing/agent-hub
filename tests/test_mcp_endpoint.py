"""MCP 传输的进程内测试：initialize、tools/list、tools/call、协议错误与 SSE。

请求走 FastAPI 应用上的标准 MCP SDK 传输（不再是 Flask blueprint）。
"""

import json

from tests.conftest import bearer, login, register

ACCEPT = {"Accept": "application/json"}


async def open_session(client, tokens):
    """建立 MCP 会话（initialize + initialized），返回后续请求需要的头。"""
    init = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        headers={**ACCEPT, **bearer(tokens)},
    )
    headers = {
        **ACCEPT,
        **bearer(tokens),
        "Mcp-Session-Id": init.headers["mcp-session-id"],
        "MCP-Protocol-Version": "2025-03-26",
    }
    await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=headers,
    )
    return headers


def _body(method, params=None, msg_id=1):
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}


async def post_json(client, tokens, body, session_headers=None, extra_headers=None):
    headers = {**ACCEPT, **bearer(tokens)}
    if session_headers is not None:
        headers = {**session_headers, **(extra_headers or {})}
    else:
        headers = {**headers, **(extra_headers or {})}
    return await client.post("/mcp", json=body, headers=headers)


async def rpc(client, tokens, method, params=None, msg_id=1, extra_headers=None):
    session_headers = await open_session(client, tokens)
    return await post_json(
        client,
        tokens,
        _body(method, params, msg_id),
        session_headers=session_headers,
        extra_headers=extra_headers,
    )


async def two_users(client):
    await register(client, "alice")
    await register(client, "bob")
    return await login(client, "alice"), await login(client, "bob")


async def test_initialize_lists_capabilities(client):
    alice, _ = await two_users(client)
    init_params = {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    }
    response = await post_json(client, alice, _body("initialize", init_params))
    result = response.json()["result"]
    assert result["protocolVersion"] == "2025-03-26"
    assert set(result["capabilities"]) == {"tools", "resources", "prompts"}
    assert result["serverInfo"]["name"] == "hub-server"

    # 不认识的协议版本时回落到服务端支持的最新握手版本
    unknown = await post_json(
        client,
        alice,
        _body("initialize", {**init_params, "protocolVersion": "1999-01-01"}, msg_id=2),
    )
    assert unknown.json()["result"]["protocolVersion"] == "2025-11-25"


async def test_tools_list_matches_registry(client):
    alice, _ = await two_users(client)
    listed = (await rpc(client, alice, "tools/list")).json()["result"]["tools"]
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


async def test_tools_call_returns_text_content(client):
    alice, _ = await two_users(client)
    result = (
        await rpc(client, alice, "tools/call", {"name": "add", "arguments": {"a": 1, "b": 2}})
    ).json()["result"]
    assert result == {"content": [{"type": "text", "text": "3"}], "isError": False}


async def test_orders_are_isolated_between_users(client):
    alice, bob = await two_users(client)
    created = await rpc(
        client, alice, "tools/call", {"name": "create_order", "arguments": {"amount": 9.9}}
    )
    assert (
        json.loads(created.json()["result"]["content"][0]["text"])["owner_id"]
        == alice["user"]["id"]
    )

    async def call(tokens, name, arguments):
        result = (
            await rpc(client, tokens, "tools/call", {"name": name, "arguments": arguments})
        ).json()["result"]
        text = result["content"][0]["text"]
        return result["isError"], text if result["isError"] else json.loads(text)

    # bob 看不到 alice 的订单，错误信息与"订单根本不存在"时一致
    is_error, text = await call(bob, "query_order", {"order_id": 1})
    assert is_error and text == "订单不存在: 1"
    assert await call(bob, "list_orders", {}) == (False, [])

    # alice 是第一个注册的用户，即管理员，能看到所有订单
    assert (await call(bob, "create_order", {"amount": 50, "status": "paid"}))[1]["id"] == 2
    is_error, orders = await call(alice, "list_orders", {"status": "paid"})
    assert not is_error and [o["id"] for o in orders] == [2]

    # 业务校验失败也走 isError
    assert (await call(alice, "create_order", {"amount": -1}))[0] is True
    assert (await call(alice, "create_order", {"amount": 1, "status": "bogus"}))[0] is True


async def test_tool_result_can_be_json_or_plain_text(client):
    alice, _ = await two_users(client)
    for arguments, expected in [({"a": 1.5, "b": 1}, "2.5"), ({"a": 1e30, "b": 0}, "1e+30")]:
        result = (
            await rpc(client, alice, "tools/call", {"name": "add", "arguments": arguments})
        ).json()["result"]
        assert result["content"][0]["text"] == expected


async def test_sse_response_when_json_is_not_accepted(client):
    alice, _ = await two_users(client)
    headers = {"Accept": "text/event-stream", **bearer(alice)}
    init = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        headers=headers,
    )
    session_headers = {
        **headers,
        "Mcp-Session-Id": init.headers["mcp-session-id"],
        "MCP-Protocol-Version": "2025-03-26",
    }
    await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=session_headers,
    )
    response = await client.post(
        "/mcp",
        json=_body("tools/call", {"name": "add", "arguments": {"a": 1, "b": 2}}),
        headers=session_headers,
    )
    assert response.headers["content-type"].startswith("text/event-stream")
    data = [
        line[len("data: ") :] for line in response.text.splitlines() if line.startswith("data: ")
    ]
    payload = json.loads(data[0])
    assert payload["result"] == {"content": [{"type": "text", "text": "3"}], "isError": False}


async def test_protocol_level_errors(client):
    alice, _ = await two_users(client)
    session_headers = await open_session(client, alice)

    unknown = (await post_json(client, alice, _body("no/such_method"), session_headers)).json()
    assert unknown["error"]["code"] == -32601 and unknown["id"] == 1

    bad_arguments = (
        await post_json(
            client,
            alice,
            _body("tools/call", {"name": "add", "arguments": [1, 2]}),
            session_headers,
        )
    ).json()
    assert bad_arguments["error"]["code"] == -32602

    malformed = await client.post(
        "/mcp", content="{not json", headers={**session_headers, "Content-Type": "application/json"}
    )
    assert malformed.status_code == 400 and malformed.json()["error"]["code"] == -32700
    for body in ("[1, 2]", '{"jsonrpc":"2.0","id":1}', '{"jsonrpc":"2.0","id":1,"method":5}'):
        response = await client.post(
            "/mcp",
            content=body,
            headers={**session_headers, "Content-Type": "application/json"},
        )
        assert response.status_code == 400 and response.json()["error"]["code"] == -32602


async def test_notification_gets_no_body(client):
    alice, _ = await two_users(client)
    session_headers = await open_session(client, alice)
    response = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=session_headers,
    )
    assert response.status_code == 202 and response.content == b""


async def test_get_and_delete_are_not_supported(client):
    alice, _ = await two_users(client)
    session_headers = await open_session(client, alice)
    for method in ("GET", "DELETE"):
        response = await client.request(method, "/mcp", headers=session_headers)
        assert response.status_code in (400, 404, 405)
