"""Tool Bridge转发端点 /api/model-config/current 的测试：鉴权与上游错误映射。

这条链路是 agent 取全局配置的唯一路径；上游 401/5xx 的映射错误会让 agent 把所有
聊天都当 502。错误体遵循 FastAPI 标准：``{"detail": {"code", "message"}}``。
"""

from __future__ import annotations

import httpx
import pytest
import tool_bridge.config_forward as config_forward
from tool_bridge.app import create_app
from tool_bridge.client import McpClient
from tool_bridge.pool import McpConnectionPool, PoolConfig

from tests.asgi_utils import async_client


@pytest.fixture(autouse=True)
def clear_forward_cache():
    config_forward._cache.clear()
    yield
    config_forward._cache.clear()


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeConfigClient:
    """替代 httpx.AsyncClient：记录请求并按用例返回响应或抛错。"""

    def __init__(self, response: FakeResponse | None = None, error: Exception | None = None):
        self.response = response
        self.error = error
        self.calls: list[dict] = []

    async def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "timeout": timeout})
        if self.error is not None:
            raise self.error
        assert self.response is not None
        return self.response


def _auth():
    return {"Authorization": "Bearer any-token"}


async def test_requires_token():
    app = create_app(mcp_url="http://127.0.0.1:8001/mcp")
    async with async_client(app) as client:
        response = await client.get("/api/model-config/current")
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthorized"
    assert response.headers["www-authenticate"] == "Bearer"


async def test_forwards_success():
    fake = FakeConfigClient(
        FakeResponse(
            200,
            {
                "base_url": "https://mock",
                "api_key": "k",
                "model": "mock-pro",
                "reasoning_effort": "high",
                "source": "db",
            },
        )
    )
    app = create_app(mcp_url="http://127.0.0.1:8001/mcp", config_client=fake)
    async with async_client(app) as client:
        response = await client.get("/api/model-config/current", headers=_auth())

    assert response.status_code == 200
    assert response.json()["api_key"] == "k"
    assert fake.calls[0]["url"] == "http://127.0.0.1:8001/api/model-config/current"
    assert fake.calls[0]["headers"]["Authorization"] == "Bearer any-token"


async def test_upstream_401_maps_to_401():
    fake = FakeConfigClient(FakeResponse(401, {"detail": {"code": "unauthorized"}}))
    app = create_app(mcp_url="http://127.0.0.1:8001/mcp", config_client=fake)
    async with async_client(app) as client:
        response = await client.get("/api/model-config/current", headers=_auth())
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthorized"


async def test_upstream_5xx_maps_to_502():
    fake = FakeConfigClient(FakeResponse(500, {}))
    app = create_app(mcp_url="http://127.0.0.1:8001/mcp", config_client=fake)
    async with async_client(app) as client:
        response = await client.get("/api/model-config/current", headers=_auth())
    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "mcp_unavailable"


async def test_network_error_maps_to_502():
    fake = FakeConfigClient(error=httpx.ConnectError("down"))
    app = create_app(mcp_url="http://127.0.0.1:8001/mcp", config_client=fake)
    async with async_client(app) as client:
        response = await client.get("/api/model-config/current", headers=_auth())
    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "mcp_unavailable"


async def test_tool_bridge_ignores_env_proxies(monkeypatch):
    """MCP 客户端不能继承代理环境变量，否则 127.0.0.1 会被代理转成 502。"""
    import tool_bridge.pool as pool_module

    captured = {}

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            raise RuntimeError("stop before network")

    monkeypatch.setattr(pool_module.httpx2, "AsyncClient", FakeAsyncClient)
    pool = McpConnectionPool(PoolConfig())
    try:
        client = McpClient("http://127.0.0.1:8001/mcp", pool=pool)
        with pytest.raises(RuntimeError, match="stop before network"):
            await client.alist_tools("token")
    finally:
        await pool.close_all()

    assert captured.get("trust_env") is False
