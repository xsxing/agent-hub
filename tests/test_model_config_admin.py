"""全局模型配置 API 的测试：保存/读取（key 脱敏）、回退、供应商拉取。"""

import json

import pytest

from tests.conftest import PASSWORD, bearer, login, register

CFG_URL = "/api/admin/model-config"
TEST_URL = "/api/admin/model-config/test"
CURRENT_URL = "/api/model-config/current"
OPTIONS_URL = "/api/model-config/options"


@pytest.fixture
def admin_and_user(client):
    register(client, "alice")  # 首个 = admin
    register(client, "bob")
    return login(client, "alice"), login(client, "bob")


def test_non_admin_forbidden(client, admin_and_user):
    _, user_tokens = admin_and_user
    for method, path, body in (
        ("post", CFG_URL, {"base_url": "https://api.deepseek.com", "model": "m"}),
        ("get", CFG_URL, None),
        ("post", TEST_URL, {"base_url": "https://api.deepseek.com", "api_key": "sk-x"}),
    ):
        r = getattr(client, method)(path, json=body, headers=bearer(user_tokens))
        assert r.status_code == 403, (method, path, r.status_code)


def test_save_and_read_masked_key(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = client.post(CFG_URL, json={
        "base_url": "https://api.deepseek.com",
        "api_key": "sk-abcdef123456",
        "model": "deepseek-flash",
        "reasoning_effort": "high",
    }, headers=bearer(admin_tokens))
    assert r.status_code == 200
    body = r.get_json()
    assert body["configured"] is True
    assert body["api_key_masked"].startswith("sk-a") and "****" in body["api_key_masked"]
    assert "abcdef123456" not in json.dumps(body)  # 任何字段都不含明文 key

    r = client.get(CFG_URL, headers=bearer(admin_tokens))
    assert r.get_json()["api_key_masked"].startswith("sk-a")


def test_empty_api_key_keeps_old_value(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    client.post(CFG_URL, json={
        "base_url": "https://api.deepseek.com", "api_key": "sk-oldkey12345",
        "model": "deepseek-flash",
    }, headers=bearer(admin_tokens))
    # 再保存：不带 api_key（保持旧值），只改 model
    r = client.post(CFG_URL, json={
        "base_url": "https://api.deepseek.com", "model": "deepseek-v4-pro",
        "reasoning_effort": "low",
    }, headers=bearer(admin_tokens))
    assert r.status_code == 200
    r = client.get(CURRENT_URL, headers=bearer(admin_tokens))
    body = r.get_json()
    assert body["model"] == "deepseek-v4-pro" and body["reasoning_effort"] == "low"
    assert body["api_key"] == "sk-oldkey12345"  # current 端点供 agent 使用，含明文


def test_current_requires_login(client):
    assert client.get(CURRENT_URL).status_code == 401


def test_current_fallback_to_env(client, admin_and_user, monkeypatch):
    """未配置时回退环境变量 + deepseek-chat。"""
    admin_tokens, _ = admin_and_user
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-envkey999")
    r = client.get(CURRENT_URL, headers=bearer(admin_tokens))
    body = r.get_json()
    assert body["source"] == "env" and body["api_key"] == "sk-envkey999" and body["model"] == "deepseek-chat"


def test_current_no_env_no_config(client, admin_and_user, monkeypatch):
    admin_tokens, _ = admin_and_user
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    r = client.get(CURRENT_URL, headers=bearer(admin_tokens))
    body = r.get_json()
    assert body["source"] == "env" and body["api_key"] == ""


def test_save_invalid_effort_rejected(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = client.post(CFG_URL, json={
        "base_url": "https://api.deepseek.com", "api_key": "sk-x",
        "model": "m", "reasoning_effort": "ultra",
    }, headers=bearer(admin_tokens))
    assert r.status_code == 400


def test_save_requires_base_url_and_model(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = client.post(CFG_URL, json={"api_key": "sk-x"}, headers=bearer(admin_tokens))
    assert r.status_code == 400


def test_test_connection_success_with_effort(client, admin_and_user, monkeypatch):
    """供应商 200 + effort 字段：返回 id/name/effort_levels；effort 缺失容忍。"""
    admin_tokens, _ = admin_and_user

    class FakeResponse:
        status_code = 200
        def json(self):
            return {"data": [
                {"id": "deepseek-flash", "name": "DeepSeek-V4.1-Flash",
                 "effort": {"supported_levels": ["low", "high", "max"]}},
                {"id": "plain-model"},  # 无 effort / name 字段
            ]}

    calls = {}
    def fake_get(url, headers=None, timeout=None):
        calls["url"] = url
        calls["auth"] = headers.get("Authorization")
        return FakeResponse()

    monkeypatch.setattr("requests.get", fake_get)
    r = client.post(TEST_URL, json={
        "base_url": "https://api.deepseek.com", "api_key": "sk-good",
    }, headers=bearer(admin_tokens))
    assert r.status_code == 200, r.get_json()
    models = r.get_json()["models"]
    assert models[0] == {"id": "deepseek-flash", "name": "DeepSeek-V4.1-Flash", "effort_levels": ["low", "high", "max"]}
    assert models[1] == {"id": "plain-model", "name": "plain-model", "effort_levels": None}
    assert calls["url"] == "https://api.deepseek.com/models"
    assert calls["auth"] == "Bearer sk-good"


def test_test_connection_bad_key(client, admin_and_user, monkeypatch):
    admin_tokens, _ = admin_and_user

    class FakeResponse:
        status_code = 401
        def json(self):
            return {"error": {"message": "auth"}}

    monkeypatch.setattr("requests.get", lambda *a, **k: FakeResponse())
    r = client.post(TEST_URL, json={
        "base_url": "https://api.deepseek.com", "api_key": "sk-bad",
    }, headers=bearer(admin_tokens))
    assert r.status_code == 401 and "密钥" in r.get_json()["message"]


def test_test_connection_network_error(client, admin_and_user, monkeypatch):
    import requests as requests_lib
    admin_tokens, _ = admin_and_user

    def fake_get(*a, **k):
        raise requests_lib.ConnectionError("boom")

    monkeypatch.setattr("requests.get", fake_get)
    r = client.post(TEST_URL, json={
        "base_url": "https://unreachable.example", "api_key": "sk-x",
    }, headers=bearer(admin_tokens))
    assert r.status_code == 502


def test_test_connection_requires_key(client, admin_and_user):
    """未填 Key：后端也拒绝（前端另有预检）。"""
    admin_tokens, _ = admin_and_user
    r = client.post(TEST_URL, json={"base_url": "https://api.deepseek.com"}, headers=bearer(admin_tokens))
    assert r.status_code == 400 and "Key" in r.get_json()["message"]


def test_options_endpoint_no_key_leak(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    client.post(CFG_URL, json={
        "base_url": "https://api.deepseek.com", "api_key": "sk-abcdef123456",
        "model": "deepseek-flash", "reasoning_effort": "high",
    }, headers=bearer(admin_tokens))
    # options 登录用户可读（供会话切换控件），不含 key
    _, user_tokens = admin_and_user
    r = client.get(OPTIONS_URL, headers=bearer(user_tokens))
    assert r.status_code == 200
    body = r.get_json()
    assert "api_key" not in json.dumps(body) and "cipher" not in json.dumps(body)
    assert isinstance(body.get("models"), list) and body["models"][0]["id"]
    assert body["reasoning_effort"] in ("low", "high", "max")


def test_options_returns_pulled_model_list(client, admin_and_user, monkeypatch):
    """管理员拉到的完整模型列表应持久化：非管理员/刷新页面后也能选多个模型。"""
    admin_tokens, user_tokens = admin_and_user

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"data": [
                {"id": "mock-fast", "name": "Mock Fast",
                 "effort": {"supported_levels": ["low", "high"]}},
                {"id": "mock-pro", "name": "Mock Pro",
                 "effort": {"supported_levels": ["low", "high", "max"]}},
            ]}

    monkeypatch.setattr("requests.get", lambda *a, **k: FakeResponse())
    pull = client.post(TEST_URL, json={
        "base_url": "https://mock.example", "api_key": "sk-good",
    }, headers=bearer(admin_tokens))
    assert pull.status_code == 200, pull.get_json()
    client.post(CFG_URL, json={
        "base_url": "https://mock.example", "api_key": "sk-good",
        "model": "mock-pro", "reasoning_effort": "high",
    }, headers=bearer(admin_tokens))

    body = client.get(OPTIONS_URL, headers=bearer(user_tokens)).get_json()
    assert [m["id"] for m in body["models"]] == ["mock-fast", "mock-pro"]
    assert body["models"][1]["effort_levels"] == ["low", "high", "max"]
    # 当前全局模型必须单独给出：列表第一项不一定是配置选中的那个
    assert body["model"] == "mock-pro"
