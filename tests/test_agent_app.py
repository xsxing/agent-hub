"""agent 服务骨架测试：/health 免鉴权，其余请求透传 JWT 给Hub Server验证。

agent_app / agent_client fixtures 已移入 tests/conftest.py（Task 5），
供聊天/简历端点测试共用。

鉴权状态码约定（端到端验收后修订）：Hub Server回 401 才是令牌无效（agent 回
401）；Hub Server其他非 200 状态码、响应体异常或不可达一律 502 auth_unavailable，
不能把后端故障当成令牌问题踢用户下线。
"""

import json

import pytest
import requests
from agent_runtime.app import AuthError, AuthUnavailable, create_app, verify_user

from tests.conftest import login, register

DEAD_AUTH_URL = "http://127.0.0.1:1"  # 没有服务在监听的端口


def test_health_no_auth(agent_client):
    response = agent_client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_missing_token_401(agent_client):
    response = agent_client.get("/api/resume/list")
    assert response.status_code == 401
    assert response.get_json() == {"error": "unauthorized"}


def test_non_bearer_scheme_401(agent_client):
    response = agent_client.get("/api/resume/list", headers={"Authorization": "Basic abc"})
    assert response.status_code == 401
    assert response.get_json() == {"error": "unauthorized"}


def test_invalid_token_401(agent_client):
    response = agent_client.get("/api/resume/list", headers={"Authorization": "Bearer garbage"})
    assert response.status_code == 401
    assert response.get_json() == {"error": "unauthorized"}


def test_auth_server_down_502(agent_app, monkeypatch):
    monkeypatch.setenv("HUB_SERVER_URL", DEAD_AUTH_URL)
    app = create_app()
    client = app.test_client()
    response = client.get("/api/resume/list", headers={"Authorization": "Bearer whatever"})
    assert response.status_code == 502
    assert response.get_json() == {
        "error": "auth_unavailable",
        "message": "登录服务暂时不可用，请稍后再试",
    }


def _stub_auth_me(monkeypatch, status, payload=None, raw=None):
    """把 requests.get 桩成Hub Server对 /api/auth/me 的固定应答。"""
    response = requests.Response()
    response.status_code = status
    if raw is not None:
        body = raw
    elif isinstance(payload, str):
        body = payload
    else:
        body = json.dumps(payload)
    response._content = body.encode("utf-8")
    monkeypatch.setattr(requests, "get", lambda *a, **k: response)


def test_verify_upstream_5xx_is_not_unauthorized(agent_client, monkeypatch):
    """Hub Server对 /api/auth/me 回 500（如重启后的连接池故障）：502 而非 401。

    401 会让前端清掉令牌踢用户回登录页；鉴权服务故障必须回 502
    auth_unavailable，让前端可重试。
    """
    _stub_auth_me(monkeypatch, 500)
    response = agent_client.get("/api/resume/list", headers={"Authorization": "Bearer whatever"})
    assert response.status_code == 502
    assert response.get_json() == {
        "error": "auth_unavailable",
        "message": "登录服务暂时不可用，请稍后再试",
    }


def test_verify_upstream_5xx_via_errorhandler_message(agent_app):
    """app 级 errorhandler 兜底：AuthUnavailable 即使绕过 before_request 也是 502。"""
    with agent_app.test_request_context():
        response = agent_app.handle_user_exception(
            AuthUnavailable("Hub Server响应异常（HTTP 500）")
        )
    assert response.status_code == 502
    assert response.get_json()["error"] == "auth_unavailable"


def test_verify_upstream_200_with_malformed_body_502(agent_client, monkeypatch):
    """Hub Server回 200 但响应体不是含整数 id 的 JSON 对象：同样 502。"""
    cases = [
        ["id", 1],  # JSON 数组
        {"username": "x"},  # 对象但没有 id
        {"id": "1"},  # id 不是整数
        "plain text",  # JSON 标量（由 raw 分支覆盖）
    ]
    for payload in cases:
        if isinstance(payload, str):
            _stub_auth_me(monkeypatch, 200, raw=payload)
        else:
            _stub_auth_me(monkeypatch, 200, payload=payload)
        response = agent_client.get(
            "/api/resume/list", headers={"Authorization": "Bearer whatever"}
        )
        assert response.status_code == 502, payload
        assert response.get_json()["error"] == "auth_unavailable", payload

    # 200 但响应体根本不是 JSON（如网关返回 HTML 页）
    _stub_auth_me(monkeypatch, 200, raw="<html>gateway</html>")
    response = agent_client.get("/api/resume/list", headers={"Authorization": "Bearer whatever"})
    assert response.status_code == 502
    assert response.get_json()["error"] == "auth_unavailable"


def test_verify_user_upstream_error_raises_auth_unavailable(monkeypatch):
    """verify_user 直接单测：401 仍是 AuthError，其余非 200 是 AuthUnavailable。"""
    _stub_auth_me(monkeypatch, 401, {"error": "unauthorized"})
    with pytest.raises(AuthError):
        verify_user("bad-token", "http://auth:1")

    _stub_auth_me(monkeypatch, 503, {"error": "unavailable"})
    with pytest.raises(AuthUnavailable) as exc_info:
        verify_user("good-token", "http://auth:1")
    # 异常信息不携带令牌，也不含 URL 里的凭据
    assert "bad-token" not in str(exc_info.value)
    assert "good-token" not in str(exc_info.value)

    _stub_auth_me(monkeypatch, 200, {"id": 1, "username": "u", "role": "user"})
    assert verify_user("t", "http://auth:1") == {"id": 1, "username": "u", "role": "user"}


def test_valid_token_passes(agent_app, live_server, client):
    """注册+登录拿真 token，verify_user 换回用户信息。"""
    from flask import current_app

    register(client, "alice")
    tokens = login(client, "alice")
    token = tokens["access_token"]

    with agent_app.test_request_context():
        user = verify_user(token, current_app.config["HUB_SERVER_URL"])
        assert user == {"id": 1, "username": "alice", "role": "admin"}

    # 令牌无效时 verify_user 抛 AuthError
    with agent_app.test_request_context():
        with pytest.raises(AuthError):
            verify_user("garbage", agent_app.config["HUB_SERVER_URL"])


def test_config_defaults(agent_app):
    assert agent_app.config["HUB_SERVER_URL"].startswith("http://127.0.0.1:")
    assert agent_app.config["TOOL_BRIDGE_URL"] == "http://127.0.0.1:8002"
    assert callable(agent_app.config["DEEPSEEK"])


def test_create_app_starts_without_api_key_config_checked_lazily(monkeypatch, agent_database_url):
    """模型 Key 改为页面可配（存库）后，启动不再 fail fast：

    未配置时应用照常启动，首次 LLM 请求由配置解析返回 502 类错误
    （此前是启动即 RuntimeError，见 openspec change add-user-management-and-model-config）。
    """
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    app = create_app()
    assert app.config["DEEPSEEK"] is not None


def test_explicit_urls_override_env(monkeypatch, agent_database_url):
    monkeypatch.setenv("HUB_SERVER_URL", "http://from-env:9999")
    monkeypatch.setenv("TOOL_BRIDGE_URL", "http://from-env:8888")
    monkeypatch.setenv(
        "AGENT_RUNTIME_DATABASE_URL", agent_database_url
    )  # 库须已迁移，启动自检才能过
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    app = create_app(auth_url="http://explicit-auth:1", mcp_url="http://explicit-mcp:2")
    assert app.config["HUB_SERVER_URL"] == "http://explicit-auth:1"
    assert app.config["TOOL_BRIDGE_URL"] == "http://explicit-mcp:2"


def test_injected_deepseek_is_stored(monkeypatch, agent_database_url):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)  # 注入 fake 时不应要求真实 Key
    monkeypatch.setenv(
        "AGENT_RUNTIME_DATABASE_URL", agent_database_url
    )  # 库须已迁移，启动自检才能过
    fake = lambda messages, tools=None, temperature=0.3: ("ok", [])  # noqa: E731
    app = create_app(deepseek=fake)
    assert app.config["DEEPSEEK"] is fake
