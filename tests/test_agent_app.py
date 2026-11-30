"""agent 服务骨架测试：/health 免鉴权，其余请求透传 JWT 给 Hub Server 验证。

鉴权状态码约定：Hub Server 回 401 才是令牌无效（agent 回 401）；Hub Server
其他非 200 状态码、响应体异常或不可达一律 502 auth_unavailable。
"""

import json

import httpx
import pytest
from agent_runtime import app as app_module
from agent_runtime.app import AuthError, AuthUnavailable, create_app, verify_user
from asgi_lifespan import LifespanManager

from tests.asgi_utils import async_client
from tests.conftest import login, register

DEAD_AUTH_URL = "http://127.0.0.1:1"


async def test_health_no_auth(agent_client):
    response = await agent_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_missing_token_401(agent_client):
    response = await agent_client.get("/api/resume/list")
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthorized"
    assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_non_bearer_scheme_401(agent_client):
    response = await agent_client.get("/api/resume/list", headers={"Authorization": "Basic abc"})
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthorized"


async def test_invalid_token_401(agent_client):
    response = await agent_client.get(
        "/api/resume/list", headers={"Authorization": "Bearer garbage"}
    )
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthorized"


async def test_auth_server_down_502(monkeypatch, agent_database_url):
    monkeypatch.setenv("HUB_SERVER_URL", DEAD_AUTH_URL)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    app = create_app()
    async with LifespanManager(app):
        async with async_client(app) as client:
            response = await client.get(
                "/api/resume/list", headers={"Authorization": "Bearer whatever"}
            )
    assert response.status_code == 502
    assert response.json() == {
        "detail": {
            "code": "auth_unavailable",
            "message": "登录服务暂时不可用，请稍后再试",
        }
    }


def _stub_auth_me(monkeypatch, status, payload=None, raw=None):
    """把 verify_user 依赖的 httpx 请求桩成固定应答。"""
    if raw is not None:
        body = raw.encode("utf-8")
    elif isinstance(payload, str):
        body = payload.encode("utf-8")
    else:
        body = json.dumps(payload).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body, headers={"content-type": "application/json"})

    return handler


async def test_verify_upstream_5xx_is_not_unauthorized(agent_client, monkeypatch):
    async def unavailable(*args, **kwargs):
        raise AuthUnavailable("Hub Server响应异常（HTTP 500）")

    monkeypatch.setattr(app_module, "verify_user", unavailable)
    response = await agent_client.get(
        "/api/resume/list", headers={"Authorization": "Bearer whatever"}
    )
    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "auth_unavailable"


async def test_verify_upstream_200_with_malformed_body_502(monkeypatch):
    cases = [
        ["id", 1],
        {"username": "x"},
        {"id": "1"},
        "plain text",
        "<html>gateway</html>",
    ]
    for payload in cases:
        handler = _stub_auth_me(
            monkeypatch, 200, payload=payload, raw=payload if isinstance(payload, str) else None
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(AuthUnavailable):
                await verify_user("whatever", "http://auth:1", client=client)


async def test_verify_user_upstream_error_raises_auth_unavailable(monkeypatch):
    handler = _stub_auth_me(monkeypatch, 401, {"error": "unauthorized"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AuthError):
            await verify_user("bad-token", "http://auth:1", client=client)

    handler = _stub_auth_me(monkeypatch, 503, {"error": "unavailable"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AuthUnavailable) as exc_info:
            await verify_user("good-token", "http://auth:1", client=client)
    assert "bad-token" not in str(exc_info.value)
    assert "good-token" not in str(exc_info.value)

    handler = _stub_auth_me(monkeypatch, 200, {"id": 1, "username": "u", "role": "user"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        user = await verify_user("t", "http://auth:1", client=client)
    assert user == {"id": 1, "username": "u", "role": "user"}


async def test_valid_token_passes(agent_app, live_server, client):
    """注册+登录拿真 token，verify_user 换回用户信息。"""
    await register(client, "alice")
    tokens = await login(client, "alice")
    token = tokens["access_token"]

    user = await verify_user(token, agent_app.config["HUB_SERVER_URL"])
    assert user == {"id": 1, "username": "alice", "role": "admin"}

    with pytest.raises(AuthError):
        await verify_user("garbage", agent_app.config["HUB_SERVER_URL"])


async def test_config_defaults(agent_app):
    assert agent_app.config["HUB_SERVER_URL"].startswith("http://127.0.0.1:")
    assert agent_app.config["TOOL_BRIDGE_URL"] == "http://127.0.0.1:8002"
    assert agent_app.config["LLM_GATEWAY"] is None


async def test_create_app_starts_without_api_key_config_checked_lazily(
    monkeypatch, agent_database_url
):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    app = create_app()
    assert app.config["LLM_GATEWAY"] is None


async def test_explicit_urls_override_env(monkeypatch, agent_database_url):
    monkeypatch.setenv("HUB_SERVER_URL", "http://from-env:9999")
    monkeypatch.setenv("TOOL_BRIDGE_URL", "http://from-env:8888")
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    app = create_app(auth_url="http://explicit-auth:1", mcp_url="http://explicit-mcp:2")
    assert app.config["HUB_SERVER_URL"] == "http://explicit-auth:1"
    assert app.config["TOOL_BRIDGE_URL"] == "http://explicit-mcp:2"


async def test_injected_deepseek_is_stored(monkeypatch, agent_database_url):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    from agent_runtime.framework.llm import FakeGateway

    fake = FakeGateway()
    app = create_app(llm_gateway=fake)
    assert app.config["LLM_GATEWAY"] is fake
