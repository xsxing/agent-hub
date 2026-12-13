"""Tool Bridge 鉴权与 CLI 凭据路径。

覆盖 FastAPI 应用的公开健康检查 / Bearer 依赖（标准错误体），以及 CLI 的
默认凭据文件路径与 env 覆盖。
"""

from __future__ import annotations

from tool_bridge.app import create_app
from tool_bridge.call import _credentials_path

from tests.asgi_utils import async_client


def test_default_credentials_path_uses_new_name(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TOOL_BRIDGE_CREDENTIALS", raising=False)
    path = _credentials_path()
    assert path == tmp_path / ".agent_hub_tool_bridge_credentials.json"
    assert not path.exists()


def test_env_override_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    override = tmp_path / "custom.json"
    monkeypatch.setenv("TOOL_BRIDGE_CREDENTIALS", str(override))
    assert _credentials_path() == override


# ---------- FastAPI 应用：健康检查与 Bearer 依赖 ----------


async def test_health_is_public():
    app = create_app(mcp_url="http://127.0.0.1:8001/mcp")
    async with async_client(app) as client:
        response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["pool"]["max_sessions"] == 100


async def test_api_routes_require_bearer():
    app = create_app(mcp_url="http://127.0.0.1:8001/mcp")
    async with async_client(app) as client:
        for path in ("/api/tools", "/api/model-config/current"):
            response = await client.get(path)
            assert response.status_code == 401
            assert response.json()["detail"]["code"] == "unauthorized"
            assert response.headers["www-authenticate"] == "Bearer"


async def test_call_rejects_non_object_json_body():
    app = create_app(mcp_url="http://127.0.0.1:8001/mcp")
    async with async_client(app) as client:
        response = await client.post(
            "/api/tools/echo/call",
            json=[1, 2],
            headers={"Authorization": "Bearer any-token"},
        )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_request"


async def test_unreachable_mcp_maps_to_502():
    app = create_app(mcp_url="http://127.0.0.1:1/mcp")
    try:
        async with async_client(app) as client:
            response = await client.get("/api/tools", headers={"Authorization": "Bearer any-token"})
    finally:
        await app.state.mcp_client.aclose()
    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "mcp_unavailable"
