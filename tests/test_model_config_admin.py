"""全局模型配置 API 的测试：保存/读取（key 脱敏）、回退、供应商拉取。"""

import json

import httpx
import pytest
from hub_server.models import ModelConfig
from sqlalchemy import select

from tests.conftest import bearer, login, register

CFG_URL = "/api/admin/model-config"
TEST_URL = "/api/admin/model-config/test"
CURRENT_URL = "/api/model-config/current"
OPTIONS_URL = "/api/model-config/options"


@pytest.fixture
async def admin_and_user(client):
    await register(client, "alice")  # 首个 = admin
    await register(client, "bob")
    return await login(client, "alice"), await login(client, "bob")


async def test_non_admin_forbidden(client, admin_and_user):
    _, user_tokens = admin_and_user
    for method, path, body in (
        ("post", CFG_URL, {"base_url": "https://api.deepseek.com", "model": "m"}),
        ("get", CFG_URL, None),
        ("post", TEST_URL, {"base_url": "https://api.deepseek.com", "api_key": "sk-x"}),
    ):
        kwargs = {"json": body} if body is not None else {}
        r = await getattr(client, method)(path, headers=bearer(user_tokens), **kwargs)
        assert r.status_code == 403, (method, path, r.status_code)


async def test_save_and_read_masked_key(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = await client.post(
        CFG_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-abcdef123456",
            "model": "deepseek-flash",
            "reasoning_effort": "high",
            "context_window": 131072,
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["configured"] is True
    assert body["api_key_masked"].startswith("sk-a") and "****" in body["api_key_masked"]
    assert "abcdef123456" not in json.dumps(body)  # 任何字段都不含明文 key
    assert body["context_window"] == 131072

    r = await client.get(CFG_URL, headers=bearer(admin_tokens))
    assert r.json()["api_key_masked"].startswith("sk-a")
    assert r.json()["context_window"] == 131072


async def test_context_window_saved_and_cleared(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    payload = {
        "provider": "deepseek",
        "api_key": "sk-context-window",
        "model": "deepseek-chat",
    }

    r = await client.post(
        CFG_URL, json={**payload, "context_window": "65536"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 200, r.json()
    assert r.json()["context_window"] == 65536

    # current 端点供 agent 使用，必须包含窗口供压缩预算读取
    current = (await client.get(CURRENT_URL, headers=bearer(admin_tokens))).json()
    assert current["context_window"] == 65536

    # 再次保存不带窗口 = 清空为未配置（agent 回退预设/默认）
    r = await client.post(CFG_URL, json=payload, headers=bearer(admin_tokens))
    assert r.status_code == 200, r.json()
    assert r.json()["context_window"] is None
    current = (await client.get(CURRENT_URL, headers=bearer(admin_tokens))).json()
    assert current["context_window"] is None


@pytest.mark.parametrize("value", [0, -1, 1.5, True, "abc", "1.5"])
async def test_invalid_context_window_rejected(client, admin_and_user, value):
    admin_tokens, _ = admin_and_user
    r = await client.post(
        CFG_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-x",
            "model": "m",
            "context_window": value,
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 400
    assert "context_window" in r.json()["detail"]["message"]


async def test_empty_api_key_keeps_old_value(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    await client.post(
        CFG_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-oldkey12345",
            "model": "deepseek-flash",
        },
        headers=bearer(admin_tokens),
    )
    # 再保存：不带 api_key（保持旧值），只改 model
    r = await client.post(
        CFG_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-v4-pro",
            "reasoning_effort": "low",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200
    r = await client.get(CURRENT_URL, headers=bearer(admin_tokens))
    body = r.json()
    assert body["model"] == "deepseek-v4-pro" and body["reasoning_effort"] == "low"
    assert body["api_key"] == "sk-oldkey12345"  # current 端点供 agent 使用，含明文


async def test_current_requires_login(client):
    assert (await client.get(CURRENT_URL)).status_code == 401


async def test_current_fallback_to_env(client, admin_and_user, monkeypatch):
    """未配置时回退环境变量 + deepseek-chat。"""
    admin_tokens, _ = admin_and_user
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-envkey999")
    r = await client.get(CURRENT_URL, headers=bearer(admin_tokens))
    body = r.json()
    assert (
        body["source"] == "env"
        and body["api_key"] == "sk-envkey999"
        and body["model"] == "deepseek-chat"
    )
    assert body["context_window"] is None


async def test_current_no_env_no_config(client, admin_and_user, monkeypatch):
    admin_tokens, _ = admin_and_user
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    r = await client.get(CURRENT_URL, headers=bearer(admin_tokens))
    body = r.json()
    assert body["source"] == "env" and body["api_key"] == ""


async def test_save_invalid_effort_rejected(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = await client.post(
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


async def test_save_requires_base_url_and_model(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = await client.post(CFG_URL, json={"api_key": "sk-x"}, headers=bearer(admin_tokens))
    assert r.status_code == 400


async def test_test_connection_success_with_effort(client, admin_and_user, monkeypatch):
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
                        "context_window": 65536,
                    },
                    {"id": "plain-model"},  # 无 effort / name 字段
                ]
            }

    calls = {}

    async def fake_fetch(http_client, base_url, api_key):
        calls["url"] = base_url
        calls["auth"] = f"Bearer {api_key}"
        return FakeResponse()

    monkeypatch.setattr("hub_server.model_config_admin._fetch_models", fake_fetch)
    r = await client.post(
        TEST_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-good",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.json()
    models = r.json()["models"]
    assert models[0] == {
        "id": "deepseek-flash",
        "name": "DeepSeek-V4.1-Flash",
        "effort_levels": ["low", "high", "max"],
        "context_window": 65536,
    }
    assert models[1] == {
        "id": "plain-model",
        "name": "plain-model",
        "effort_levels": None,
        "context_window": None,
    }
    assert calls["url"] == "https://api.deepseek.com"
    assert calls["auth"] == "Bearer sk-good"


async def test_test_connection_context_window_falls_back_for_known_model(
    client, admin_and_user, monkeypatch
):
    """供应商未给 context_window 时，已知模型用内置窗口兜底。"""
    admin_tokens, _ = admin_and_user

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"data": [{"id": "deepseek-flash"}]}

    async def fake_fetch(*a, **k):
        return FakeResponse()

    monkeypatch.setattr("hub_server.model_config_admin._fetch_models", fake_fetch)
    r = await client.post(
        TEST_URL,
        json={"base_url": "https://api.deepseek.com", "api_key": "sk-good"},
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.json()
    assert r.json()["models"][0]["context_window"] == 131072


async def test_known_reasoner_is_supplemented_and_selectable(client, admin_and_user, monkeypatch):
    """DeepSeek /models 不返回 reasoner 时，拉取与 options 都要补上它。"""
    admin_tokens, user_tokens = admin_and_user

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"data": [{"id": "deepseek-flash"}]}

    async def fake_fetch(*a, **k):
        return FakeResponse()

    monkeypatch.setattr("hub_server.model_config_admin._fetch_models", fake_fetch)
    pull = await client.post(
        TEST_URL,
        json={"base_url": "https://api.deepseek.com", "api_key": "sk-good"},
        headers=bearer(admin_tokens),
    )
    assert pull.status_code == 200, pull.json()
    pulled = [model["id"] for model in pull.json()["models"]]
    assert pulled[0] == "deepseek-flash"
    assert "deepseek-reasoner" in pulled
    assert pull.json()["source"] == "remote"

    await client.post(
        CFG_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-good",
            "model": "deepseek-flash",
        },
        headers=bearer(admin_tokens),
    )
    body = (await client.get(OPTIONS_URL, headers=bearer(user_tokens))).json()
    ids = [model["id"] for model in body["models"]]
    assert ids[0] == "deepseek-flash"
    assert "deepseek-reasoner" in ids


async def test_test_connection_bad_key(client, admin_and_user, monkeypatch):
    admin_tokens, _ = admin_and_user

    class FakeResponse:
        status_code = 401

        def json(self):
            return {"error": {"message": "auth"}}

    async def fake_fetch(*a, **k):
        return FakeResponse()

    monkeypatch.setattr("hub_server.model_config_admin._fetch_models", fake_fetch)
    r = await client.post(
        TEST_URL,
        json={
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-bad",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 401 and "密钥" in r.json()["detail"]["message"]


async def test_test_connection_network_error(client, admin_and_user, monkeypatch):
    admin_tokens, _ = admin_and_user

    async def fake_fetch(*a, **k):
        raise httpx.ConnectError("boom")

    monkeypatch.setattr("hub_server.model_config_admin._fetch_models", fake_fetch)
    r = await client.post(
        TEST_URL,
        json={
            "base_url": "https://unreachable.example",
            "api_key": "sk-x",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 502


async def test_test_connection_requires_key(client, admin_and_user):
    """未填 Key：后端也拒绝（前端另有预检）。"""
    admin_tokens, _ = admin_and_user
    r = await client.post(
        TEST_URL, json={"base_url": "https://api.deepseek.com"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 400 and "Key" in r.json()["detail"]["message"]


async def test_options_endpoint_no_key_leak(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    await client.post(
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
    r = await client.get(OPTIONS_URL, headers=bearer(user_tokens))
    assert r.status_code == 200
    body = r.json()
    assert "api_key" not in json.dumps(body) and "cipher" not in json.dumps(body)
    assert isinstance(body.get("models"), list) and body["models"][0]["id"]
    assert body["reasoning_effort"] in ("low", "high", "max")


async def test_options_returns_pulled_model_list(client, admin_and_user, monkeypatch):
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
                        "context_window": 64000,
                    },
                    {
                        "id": "mock-pro",
                        "name": "Mock Pro",
                        "effort": {"supported_levels": ["low", "high", "max"]},
                        "context_window": 200000,
                    },
                ]
            }

    async def fake_fetch(*a, **k):
        return FakeResponse()

    monkeypatch.setattr("hub_server.model_config_admin._fetch_models", fake_fetch)
    pull = await client.post(
        TEST_URL,
        json={
            "base_url": "https://mock.example",
            "api_key": "sk-good",
        },
        headers=bearer(admin_tokens),
    )
    assert pull.status_code == 200, pull.json()
    await client.post(
        CFG_URL,
        json={
            "base_url": "https://mock.example",
            "api_key": "sk-good",
            "model": "mock-pro",
            "reasoning_effort": "high",
        },
        headers=bearer(admin_tokens),
    )

    body = (await client.get(OPTIONS_URL, headers=bearer(user_tokens))).json()
    assert [m["id"] for m in body["models"]] == ["mock-fast", "mock-pro"]
    assert body["models"][1]["effort_levels"] == ["low", "high", "max"]
    assert body["models"][1]["context_window"] == 200000
    # 当前全局模型必须单独给出：列表第一项不一定是配置选中的那个
    assert body["model"] == "mock-pro"


# —— 供应商预设 ——

PROVIDERS_URL = "/api/model-config/providers"


async def test_providers_endpoint_requires_login(client):
    assert (await client.get(PROVIDERS_URL)).status_code == 401


async def test_providers_endpoint_lists_presets(client, admin_and_user):
    _, user_tokens = admin_and_user
    r = await client.get(PROVIDERS_URL, headers=bearer(user_tokens))
    assert r.status_code == 200
    providers = {p["id"]: p for p in r.json()["providers"]}
    assert set(providers) == {"deepseek", "glm", "custom"}
    assert providers["glm"]["base_url"] == "https://open.bigmodel.cn/api/paas/v4"
    assert providers["glm"]["supports_effort"] is False
    assert "api_key" not in json.dumps(r.json())


async def test_save_and_read_provider_forces_preset_base_url(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = await client.post(
        CFG_URL,
        json={
            "provider": "glm",
            "api_key": "sk-glm-123456",
            "model": "glm-4.6",
            "base_url": "https://attacker.example/v1",  # 预设应忽略
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.json()
    assert r.json()["provider"] == "glm"

    body = (await client.get(CFG_URL, headers=bearer(admin_tokens))).json()
    assert body["provider"] == "glm"
    assert body["base_url"] == "https://open.bigmodel.cn/api/paas/v4"


async def test_custom_requires_base_url(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = await client.post(
        CFG_URL,
        json={
            "provider": "custom",
            "api_key": "sk-x",
            "model": "m",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 400 and "base_url" in r.json()["detail"]["message"]


async def test_invalid_provider_rejected(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = await client.post(
        CFG_URL,
        json={
            "provider": "openai",
            "base_url": "https://x",
            "model": "m",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 400


async def test_historical_config_derives_provider(client, admin_and_user, app):
    admin_tokens, _ = admin_and_user
    await client.post(
        CFG_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-abcdef123456",
            "model": "deepseek-chat",
        },
        headers=bearer(admin_tokens),
    )
    async with app.state.sessionmaker() as session:
        row = (await session.scalars(select(ModelConfig))).first()
        assert row is not None
        row.provider = None
        await session.commit()

    assert (await client.get(CFG_URL, headers=bearer(admin_tokens))).json()[
        "provider"
    ] == "deepseek"


async def test_provider_change_requires_new_key(client, admin_and_user):
    """换供应商后旧 Key 很可能无效：空 Key 保存应被拒绝，避免把错配写进库。"""
    admin_tokens, _ = admin_and_user
    await client.post(
        CFG_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-oldkey12345",
            "model": "deepseek-chat",
        },
        headers=bearer(admin_tokens),
    )
    r = await client.post(
        CFG_URL, json={"provider": "glm", "model": "glm-4.6"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 400 and "API Key" in r.json()["detail"]["message"]


async def test_glm_save_clears_effort_and_options_flags(client, admin_and_user):
    admin_tokens, user_tokens = admin_and_user
    r = await client.post(
        CFG_URL,
        json={
            "provider": "glm",
            "api_key": "sk-glm-123456",
            "model": "glm-4.6",
            "reasoning_effort": "high",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.json()
    assert r.json()["reasoning_effort"] == ""

    opt = (await client.get(OPTIONS_URL, headers=bearer(user_tokens))).json()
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


async def test_test_connection_preset_forces_base_url(client, admin_and_user, monkeypatch):
    admin_tokens, _ = admin_and_user
    calls = {}

    async def fake_fetch(http_client, base_url, api_key):
        calls["url"] = base_url
        return _fake_response(200, {"data": [{"id": "deepseek-chat"}]})

    monkeypatch.setattr("hub_server.model_config_admin._fetch_models", fake_fetch)
    r = await client.post(
        TEST_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-good",
            "base_url": "https://evil.example",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.json()
    assert calls["url"] == "https://api.deepseek.com"
    assert r.json()["source"] == "remote"


async def test_test_connection_glm_404_falls_back(client, admin_and_user, monkeypatch):
    admin_tokens, user_tokens = admin_and_user

    async def fake_fetch(*a, **k):
        return _fake_response(404)

    monkeypatch.setattr("hub_server.model_config_admin._fetch_models", fake_fetch)
    r = await client.post(
        TEST_URL,
        json={
            "provider": "glm",
            "api_key": "sk-good",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["source"] == "preset"
    assert [m["id"] for m in body["models"]] == ["glm-4.6", "glm-4.5", "glm-4.5-air"]
    assert all(m["effort_levels"] is None for m in body["models"])

    # 兜底列表也要落库，供会话切换控件使用
    await client.post(
        CFG_URL,
        json={
            "provider": "glm",
            "api_key": "sk-good",
            "model": "glm-4.6",
        },
        headers=bearer(admin_tokens),
    )
    opt = (await client.get(OPTIONS_URL, headers=bearer(user_tokens))).json()
    assert [m["id"] for m in opt["models"]] == ["glm-4.6", "glm-4.5", "glm-4.5-air"]


async def test_test_connection_200_empty_falls_back(client, admin_and_user, monkeypatch):
    admin_tokens, _ = admin_and_user

    async def fake_fetch(*a, **k):
        return _fake_response(200, {"data": []})

    monkeypatch.setattr("hub_server.model_config_admin._fetch_models", fake_fetch)
    r = await client.post(
        TEST_URL,
        json={
            "provider": "glm",
            "api_key": "sk-good",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.json()
    assert r.json()["source"] == "preset"
    assert r.json()["models"]


async def test_test_connection_custom_404_errors_without_fallback(
    client, admin_and_user, monkeypatch
):
    admin_tokens, _ = admin_and_user

    async def fake_fetch(*a, **k):
        return _fake_response(404)

    monkeypatch.setattr("hub_server.model_config_admin._fetch_models", fake_fetch)
    r = await client.post(
        TEST_URL,
        json={
            "provider": "custom",
            "api_key": "sk-good",
            "base_url": "https://custom.example/v1",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 502
    assert "models" not in r.json()


# —— 按供应商声明 supports_effort ——


async def test_current_marks_supports_effort_by_provider(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    await client.post(
        CFG_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-abcdef123456",
            "model": "deepseek-chat",
        },
        headers=bearer(admin_tokens),
    )
    body = (await client.get(CURRENT_URL, headers=bearer(admin_tokens))).json()
    assert body["provider"] == "deepseek" and body["supports_effort"] is True

    await client.post(
        CFG_URL,
        json={
            "provider": "glm",
            "api_key": "sk-glm-123456",
            "model": "glm-4.6",
        },
        headers=bearer(admin_tokens),
    )
    body = (await client.get(CURRENT_URL, headers=bearer(admin_tokens))).json()
    assert body["provider"] == "glm" and body["supports_effort"] is False
