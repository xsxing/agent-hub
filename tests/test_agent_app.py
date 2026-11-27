"""agent 服务骨架测试：/health 免鉴权，其余请求透传 JWT 给项目一验证。"""

import pytest

from agent.app import AuthError, create_app, verify_user
from tests.conftest import login, register

DEAD_AUTH_URL = "http://127.0.0.1:1"  # 没有服务在监听的端口


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url):
    """复用 conftest.live_server（项目一真跑起来）做鉴权后端；库用已迁移的用例库。"""
    monkeypatch.setenv("AUTH_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_DATABASE_URL", agent_database_url)  # 已由 Alembic 迁移到 head
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    return create_app()


@pytest.fixture
def agent_client(agent_app):
    return agent_app.test_client()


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
    monkeypatch.setenv("AUTH_SERVER_URL", DEAD_AUTH_URL)
    app = create_app()
    client = app.test_client()
    response = client.get("/api/resume/list", headers={"Authorization": "Bearer whatever"})
    assert response.status_code == 502
    assert response.get_json() == {"error": "auth_unavailable"}


def test_valid_token_passes(agent_app, live_server, client):
    """注册+登录拿真 token，verify_user 换回用户信息。"""
    from flask import current_app

    register(client, "alice")
    tokens = login(client, "alice")
    token = tokens["access_token"]

    with agent_app.test_request_context():
        user = verify_user(token, current_app.config["AUTH_SERVER_URL"])
        assert user == {"id": 1, "username": "alice", "role": "admin"}

    # 令牌无效时 verify_user 抛 AuthError
    with agent_app.test_request_context():
        with pytest.raises(AuthError):
            verify_user("garbage", agent_app.config["AUTH_SERVER_URL"])


def test_config_defaults(agent_app):
    assert agent_app.config["AUTH_SERVER_URL"].startswith("http://127.0.0.1:")
    assert agent_app.config["MCP_CLIENT_URL"] == "http://127.0.0.1:8002"
    assert callable(agent_app.config["DEEPSEEK"])


def test_create_app_fails_fast_without_api_key(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr("agent.deepseek._default_client", None)  # 清掉可能已缓存的默认客户端
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        create_app()


def test_explicit_urls_override_env(monkeypatch, agent_database_url):
    monkeypatch.setenv("AUTH_SERVER_URL", "http://from-env:9999")
    monkeypatch.setenv("MCP_CLIENT_URL", "http://from-env:8888")
    monkeypatch.setenv("AGENT_DATABASE_URL", agent_database_url)  # 库须已迁移，启动自检才能过
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    app = create_app(auth_url="http://explicit-auth:1", mcp_url="http://explicit-mcp:2")
    assert app.config["AUTH_SERVER_URL"] == "http://explicit-auth:1"
    assert app.config["MCP_CLIENT_URL"] == "http://explicit-mcp:2"


def test_injected_deepseek_is_stored(monkeypatch, agent_database_url):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)  # 注入 fake 时不应要求真实 Key
    monkeypatch.setenv("AGENT_DATABASE_URL", agent_database_url)  # 库须已迁移，启动自检才能过
    fake = lambda messages, tools=None, temperature=0.3: ("ok", [])  # noqa: E731
    app = create_app(deepseek=fake)
    assert app.config["DEEPSEEK"] is fake
