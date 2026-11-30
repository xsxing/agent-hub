"""安全加固：agent 服务的 CORS 白名单 + Hub Server 简历工具的原样存取契约。"""

import json

from tests.conftest import login, register
from tests.test_mcp_endpoint import open_session

ACCEPT = {"Accept": "application/json"}

DEV_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")


async def _preflight(client, origin):
    return await client.options(
        "/api/agents/chat/chat",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
        },
    )


async def test_cors_only_dev_origin(agent_client):
    for origin in DEV_ORIGINS:
        preflight = await _preflight(agent_client, origin)
        assert preflight.status_code in (200, 204), preflight.text
        assert preflight.headers["Access-Control-Allow-Origin"] == origin

    blocked = await _preflight(agent_client, "http://evil.com")
    assert "Access-Control-Allow-Origin" not in blocked.headers
    assert "Access-Control-Allow-Credentials" not in blocked.headers

    denied = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "你好"},
        headers={"Origin": "http://localhost:5173"},
    )
    assert denied.status_code == 401
    assert denied.json()["detail"]["code"] == "unauthorized"
    assert denied.headers["Access-Control-Allow-Origin"] == "http://localhost:5173"

    foreign = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers={"Origin": "http://evil.com"}
    )
    assert foreign.status_code == 401
    assert "Access-Control-Allow-Origin" not in foreign.headers


XSS_CONTENT = (
    '# 张三的简历\n\n<script>alert(1)</script>\n<img src=x onerror="alert(1)">\n\n正文其余部分。\n'
)


async def test_resume_preview_xss_covered(client):
    """后端只负责原样存取：<script>/<img onerror> 经 save_resume → get_resume 不被篡改。"""
    await register(client, "alice")
    headers = await open_session(client, await login(client, "alice"))

    async def rpc(name, arguments, msg_id):
        body = {
            "jsonrpc": "2.0",
            "id": msg_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        response = await client.post("/mcp", json=body, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()["result"]
        assert not result["isError"], result["content"][0]["text"]
        return json.loads(result["content"][0]["text"])

    saved = await rpc("save_resume", {"title": "我的简历", "content": XSS_CONTENT}, 1)
    fetched = await rpc("get_resume", {"resume_id": saved["id"]}, 2)
    assert saved["content"] == XSS_CONTENT
    assert fetched["content"] == XSS_CONTENT
