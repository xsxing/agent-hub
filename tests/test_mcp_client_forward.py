"""Tool Bridge转发端点 /api/model-config/current 的测试：鉴权与上游错误映射。

这条链路是 agent 取全局配置的唯一路径；缺 `requests` 依赖时它会 500，
上游 401/5xx 的映射错误会让 agent 把所有聊天都当 502。
"""

import pytest
import tool_bridge.config_forward as config_forward
from tool_bridge.app import create_app


@pytest.fixture(autouse=True)
def clear_forward_cache():
    config_forward._cache.clear()
    yield
    config_forward._cache.clear()


@pytest.fixture
def client():
    app = create_app(mcp_url="http://127.0.0.1:8001/mcp")
    return app.test_client()


def _auth():
    return {"Authorization": "Bearer any-token"}


def test_requires_token(client):
    assert client.get("/api/model-config/current").status_code == 401


def test_forwards_success(client, monkeypatch):
    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "base_url": "https://mock",
                "api_key": "k",
                "model": "mock-pro",
                "reasoning_effort": "high",
                "source": "db",
            }

    calls = {}

    def fake_get(url, headers=None, timeout=None):
        calls["url"] = url
        calls["auth"] = headers.get("Authorization")
        return FakeResponse()

    monkeypatch.setattr(config_forward.requests, "get", fake_get)

    response = client.get("/api/model-config/current", headers=_auth())

    assert response.status_code == 200
    assert response.get_json()["api_key"] == "k"
    assert calls["url"] == "http://127.0.0.1:8001/api/model-config/current"
    assert calls["auth"] == "Bearer any-token"


def test_upstream_401_maps_to_401(client, monkeypatch):
    class FakeResponse:
        status_code = 401

    monkeypatch.setattr(config_forward.requests, "get", lambda *a, **k: FakeResponse())
    assert client.get("/api/model-config/current", headers=_auth()).status_code == 401


def test_upstream_5xx_maps_to_502(client, monkeypatch):
    class FakeResponse:
        status_code = 500

    monkeypatch.setattr(config_forward.requests, "get", lambda *a, **k: FakeResponse())
    response = client.get("/api/model-config/current", headers=_auth())
    assert response.status_code == 502
    assert response.get_json()["error"] == "mcp_unavailable"


def test_network_error_maps_to_502(client, monkeypatch):
    import requests

    def boom(*a, **k):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(config_forward.requests, "get", boom)
    assert client.get("/api/model-config/current", headers=_auth()).status_code == 502


def test_tool_bridge_ignores_env_proxies(monkeypatch):
    """MCP 客户端不能继承代理环境变量，否则 127.0.0.1 会被代理转成 502。"""
    import tool_bridge.client as client_module

    captured = {}

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            raise RuntimeError("stop before network")

    monkeypatch.setattr(client_module.httpx2, "AsyncClient", FakeAsyncClient)
    client = client_module.McpClient("http://127.0.0.1:8001/mcp")
    with pytest.raises(RuntimeError, match="stop before network"):
        client.list_tools("token")

    assert captured.get("trust_env") is False
