"""全局模型配置 API 的测试：保存/读取（key 脱敏）、回退、供应商拉取。"""

import json

import pytest

from tests.conftest import bearer, login, register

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
    r = client.post(
        CFG_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-abcdef123456",
            "model": "deepseek-flash",
            "reasoning_effort": "high",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200
    body = r.get_json()
    assert body["configured"] is True
    assert body["api_key_masked"].startswith("sk-a") and "****" in body["api_key_masked"]
    assert "abcdef123456" not in json.dumps(body)  # 任何字段都不含明文 key

    r = client.get(CFG_URL, headers=bearer(admin_tokens))
    assert r.get_json()["api_key_masked"].startswith("sk-a")


def test_empty_api_key_keeps_old_value(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    client.post(
        CFG_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-oldkey12345",
            "model": "deepseek-flash",
        },
        headers=bearer(admin_tokens),
    )
    # 再保存：不带 api_key（保持旧值），只改 model
    r = client.post(
        CFG_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-v4-pro",
            "reasoning_effort": "low",
        },
        headers=bearer(admin_tokens),
    )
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
    assert (
        body["source"] == "env"
        and body["api_key"] == "sk-envkey999"
        and body["model"] == "deepseek-chat"
    )


def test_current_no_env_no_config(client, admin_and_user, monkeypatch):
    admin_tokens, _ = admin_and_user
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    r = client.get(CURRENT_URL, headers=bearer(admin_tokens))
    body = r.get_json()
    assert body["source"] == "env" and body["api_key"] == ""


def test_save_invalid_effort_rejected(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = client.post(
        CFG_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-x",
            "model": "m",
            "reasoning_effort": "ultra",
        },
        headers=bearer(admin_tokens),
    )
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
            return {
                "data": [
                    {
                        "id": "deepseek-flash",
                        "name": "DeepSeek-V4.1-Flash",
                        "effort": {"supported_levels": ["low", "high", "max"]},
                    },
                    {"id": "plain-model"},  # 无 effort / name 字段
                ]
            }

    calls = {}

    def fake_get(url, headers=None, timeout=None):
        calls["url"] = url
        calls["auth"] = headers.get("Authorization")
        return FakeResponse()

    monkeypatch.setattr("requests.get", fake_get)
    r = client.post(
        TEST_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-good",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.get_json()
    models = r.get_json()["models"]
    assert models[0] == {
        "id": "deepseek-flash",
        "name": "DeepSeek-V4.1-Flash",
        "effort_levels": ["low", "high", "max"],
    }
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
    r = client.post(
        TEST_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-bad",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 401 and "密钥" in r.get_json()["message"]


def test_test_connection_network_error(client, admin_and_user, monkeypatch):
    import requests as requests_lib

    admin_tokens, _ = admin_and_user

    def fake_get(*a, **k):
        raise requests_lib.ConnectionError("boom")

    monkeypatch.setattr("requests.get", fake_get)
    r = client.post(
        TEST_URL,
        json={
            "base_url": "https://unreachable.example",
            "api_key": "sk-x",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 502


def test_test_connection_requires_key(client, admin_and_user):
    """未填 Key：后端也拒绝（前端另有预检）。"""
    admin_tokens, _ = admin_and_user
    r = client.post(
        TEST_URL, json={"base_url": "https://api.deepseek.com"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 400 and "Key" in r.get_json()["message"]


def test_options_endpoint_no_key_leak(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    client.post(
        CFG_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-abcdef123456",
            "model": "deepseek-flash",
            "reasoning_effort": "high",
        },
        headers=bearer(admin_tokens),
    )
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
            return {
                "data": [
                    {
                        "id": "mock-fast",
                        "name": "Mock Fast",
                        "effort": {"supported_levels": ["low", "high"]},
                    },
                    {
                        "id": "mock-pro",
                        "name": "Mock Pro",
                        "effort": {"supported_levels": ["low", "high", "max"]},
                    },
                ]
            }

    monkeypatch.setattr("requests.get", lambda *a, **k: FakeResponse())
    pull = client.post(
        TEST_URL,
        json={
            "base_url": "https://mock.example",
            "api_key": "sk-good",
        },
        headers=bearer(admin_tokens),
    )
    assert pull.status_code == 200, pull.get_json()
    client.post(
        CFG_URL,
        json={
            "base_url": "https://mock.example",
            "api_key": "sk-good",
            "model": "mock-pro",
            "reasoning_effort": "high",
        },
        headers=bearer(admin_tokens),
    )

    body = client.get(OPTIONS_URL, headers=bearer(user_tokens)).get_json()
    assert [m["id"] for m in body["models"]] == ["mock-fast", "mock-pro"]
    assert body["models"][1]["effort_levels"] == ["low", "high", "max"]
    # 当前全局模型必须单独给出：列表第一项不一定是配置选中的那个
    assert body["model"] == "mock-pro"


# —— 供应商预设 ——

PROVIDERS_URL = "/api/model-config/providers"


def test_providers_endpoint_requires_login(client):
    assert client.get(PROVIDERS_URL).status_code == 401


def test_providers_endpoint_lists_presets(client, admin_and_user):
    _, user_tokens = admin_and_user
    r = client.get(PROVIDERS_URL, headers=bearer(user_tokens))
    assert r.status_code == 200
    providers = {p["id"]: p for p in r.get_json()["providers"]}
    assert set(providers) == {"deepseek", "glm", "custom"}
    assert providers["glm"]["base_url"] == "https://open.bigmodel.cn/api/paas/v4"
    assert providers["glm"]["supports_effort"] is False
    assert "api_key" not in json.dumps(r.get_json())


def test_save_and_read_provider_forces_preset_base_url(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = client.post(
        CFG_URL,
        json={
            "provider": "glm",
            "api_key": "sk-glm-123456",
            "model": "glm-4.6",
            "base_url": "https://attacker.example/v1",  # 预设应忽略
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["provider"] == "glm"

    body = client.get(CFG_URL, headers=bearer(admin_tokens)).get_json()
    assert body["provider"] == "glm"
    assert body["base_url"] == "https://open.bigmodel.cn/api/paas/v4"


def test_custom_requires_base_url(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = client.post(
        CFG_URL,
        json={
            "provider": "custom",
            "api_key": "sk-x",
            "model": "m",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 400 and "base_url" in r.get_json()["message"]


def test_invalid_provider_rejected(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = client.post(
        CFG_URL,
        json={
            "provider": "openai",
            "base_url": "https://x",
            "model": "m",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 400


def test_historical_config_derives_provider(client, admin_and_user, app):
    from hub_server.extensions import db
    from hub_server.models import ModelConfig

    admin_tokens, _ = admin_and_user
    client.post(
        CFG_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-abcdef123456",
            "model": "deepseek-chat",
        },
        headers=bearer(admin_tokens),
    )
    with app.app_context():
        row = db.session.query(ModelConfig).first()
        row.provider = None
        db.session.commit()

    assert client.get(CFG_URL, headers=bearer(admin_tokens)).get_json()["provider"] == "deepseek"


def test_provider_change_requires_new_key(client, admin_and_user):
    """换供应商后旧 Key 很可能无效：空 Key 保存应被拒绝，避免把错配写进库。"""
    admin_tokens, _ = admin_and_user
    client.post(
        CFG_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-oldkey12345",
            "model": "deepseek-chat",
        },
        headers=bearer(admin_tokens),
    )
    r = client.post(
        CFG_URL, json={"provider": "glm", "model": "glm-4.6"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 400 and "API Key" in r.get_json()["message"]


def test_glm_save_clears_effort_and_options_flags(client, admin_and_user):
    admin_tokens, user_tokens = admin_and_user
    r = client.post(
        CFG_URL,
        json={
            "provider": "glm",
            "api_key": "sk-glm-123456",
            "model": "glm-4.6",
            "reasoning_effort": "high",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["reasoning_effort"] == ""

    opt = client.get(OPTIONS_URL, headers=bearer(user_tokens)).get_json()
    assert opt["supports_effort"] is False
    assert opt["provider"] == "glm"
    assert not opt.get("reasoning_effort")


# —— 测试连接的预设与兜底 ——


def _fake_response(status, payload=None):
    class R:
        status_code = status

        def json(self):
            return payload if payload is not None else {}

    return R()


def test_test_connection_preset_forces_base_url(client, admin_and_user, monkeypatch):
    admin_tokens, _ = admin_and_user
    calls = {}

    def fake_get(url, headers=None, timeout=None):
        calls["url"] = url
        return _fake_response(200, {"data": [{"id": "deepseek-chat"}]})

    monkeypatch.setattr("requests.get", fake_get)
    r = client.post(
        TEST_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-good",
            "base_url": "https://evil.example",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.get_json()
    assert calls["url"] == "https://api.deepseek.com/models"
    assert r.get_json()["source"] == "remote"


def test_test_connection_glm_404_falls_back(client, admin_and_user, monkeypatch):
    admin_tokens, user_tokens = admin_and_user
    monkeypatch.setattr("requests.get", lambda *a, **k: _fake_response(404))
    r = client.post(
        TEST_URL,
        json={
            "provider": "glm",
            "api_key": "sk-good",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["source"] == "preset"
    assert [m["id"] for m in body["models"]] == ["glm-4.6", "glm-4.5", "glm-4.5-air"]
    assert all(m["effort_levels"] is None for m in body["models"])

    # 兜底列表也要落库，供会话切换控件使用
    client.post(
        CFG_URL,
        json={
            "provider": "glm",
            "api_key": "sk-good",
            "model": "glm-4.6",
        },
        headers=bearer(admin_tokens),
    )
    opt = client.get(OPTIONS_URL, headers=bearer(user_tokens)).get_json()
    assert [m["id"] for m in opt["models"]] == ["glm-4.6", "glm-4.5", "glm-4.5-air"]


def test_test_connection_200_empty_falls_back(client, admin_and_user, monkeypatch):
    admin_tokens, _ = admin_and_user
    monkeypatch.setattr("requests.get", lambda *a, **k: _fake_response(200, {"data": []}))
    r = client.post(
        TEST_URL,
        json={
            "provider": "glm",
            "api_key": "sk-good",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["source"] == "preset"
    assert r.get_json()["models"]


def test_test_connection_custom_404_errors_without_fallback(client, admin_and_user, monkeypatch):
    admin_tokens, _ = admin_and_user
    monkeypatch.setattr("requests.get", lambda *a, **k: _fake_response(404))
    r = client.post(
        TEST_URL,
        json={
            "provider": "custom",
            "api_key": "sk-good",
            "base_url": "https://custom.example/v1",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 502
    assert "models" not in r.get_json()


# —— 按供应商声明 supports_effort ——


def test_current_marks_supports_effort_by_provider(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    client.post(
        CFG_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-abcdef123456",
            "model": "deepseek-chat",
        },
        headers=bearer(admin_tokens),
    )
    body = client.get(CURRENT_URL, headers=bearer(admin_tokens)).get_json()
    assert body["provider"] == "deepseek" and body["supports_effort"] is True

    client.post(
        CFG_URL,
        json={
            "provider": "glm",
            "api_key": "sk-glm-123456",
            "model": "glm-4.6",
        },
        headers=bearer(admin_tokens),
    )
    body = client.get(CURRENT_URL, headers=bearer(admin_tokens)).get_json()
    assert body["provider"] == "glm" and body["supports_effort"] is False
