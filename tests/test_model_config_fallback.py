"""备用模型 fallback_models 配置：Hub Server 校验/存储与 Agent Runtime 合并。"""

import asyncio

import pytest
from agent_runtime.model_config import EffectiveConfig, merge
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from tests.asgi_utils import alembic_upgrade_async
from tests.conftest import SERVER_INI, bearer, login, register

CFG_URL = "/api/admin/model-config"
CURRENT_URL = "/api/model-config/current"
OPTIONS_URL = "/api/model-config/options"
PREVISION = "162a9f6ddc9a"


@pytest.fixture
async def admin_and_user(client):
    await register(client, "alice")  # 首个 = admin
    await register(client, "bob")
    return await login(client, "alice"), await login(client, "bob")


async def test_fallback_models_saved_and_returned(client, admin_and_user):
    admin_tokens, user_tokens = admin_and_user
    r = await client.post(
        CFG_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-fallback-123456",
            "model": "deepseek-chat",
            "fallback_models": ["deepseek-reasoner", "deepseek-chat", "deepseek-reasoner"],
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.json()
    assert r.json()["fallback_models"] == ["deepseek-reasoner"]

    current = (await client.get(CURRENT_URL, headers=bearer(user_tokens))).json()
    assert current["fallback_models"] == ["deepseek-reasoner"]

    options = (await client.get(OPTIONS_URL, headers=bearer(user_tokens))).json()
    assert options["fallback_models"] == ["deepseek-reasoner"]


async def test_fallback_models_too_many_rejected(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = await client.post(
        CFG_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-fallback-123456",
            "model": "deepseek-chat",
            "fallback_models": ["a", "b", "c", "d"],
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 400
    assert "fallback_models" in r.json()["detail"]["message"]


@pytest.mark.parametrize("value", ["not-a-list", {"a": 1}, [123], [""]])
async def test_fallback_models_invalid_shape_rejected(client, admin_and_user, value):
    admin_tokens, _ = admin_and_user
    r = await client.post(
        CFG_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-fallback-123456",
            "model": "deepseek-chat",
            "fallback_models": value,
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 400


async def test_fallback_models_cleared_when_omitted(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    payload = {
        "provider": "deepseek",
        "api_key": "sk-fallback-123456",
        "model": "deepseek-chat",
        "fallback_models": ["deepseek-reasoner"],
    }
    await client.post(CFG_URL, json=payload, headers=bearer(admin_tokens))
    r = await client.post(
        CFG_URL,
        json={**payload, "fallback_models": []},
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200
    assert r.json()["fallback_models"] == []


def test_runtime_merge_reads_fallback_models():
    cfg = merge(
        {
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-g",
            "model": "deepseek-chat",
            "fallback_models": ["deepseek-reasoner", "deepseek-v4-pro"],
        },
        None,
    )
    assert isinstance(cfg, EffectiveConfig)
    assert cfg.fallback_models == ("deepseek-reasoner", "deepseek-v4-pro")


def test_runtime_merge_filters_bad_fallback_entries():
    cfg = merge(
        {
            "api_key": "sk-g",
            "model": "deepseek-chat",
            "fallback_models": ["deepseek-chat", "backup", "backup", "", 123],
        },
        None,
    )
    assert cfg.fallback_models == ("backup",)


def test_runtime_merge_missing_fallback_defaults_empty():
    cfg = merge({"api_key": "sk-g", "model": "m"}, None)
    assert cfg.fallback_models == ()


async def test_fallback_models_migration_roundtrip(empty_database_url):
    await alembic_upgrade_async(empty_database_url, SERVER_INI, PREVISION)
    cfg = AlembicConfig(SERVER_INI)
    cfg.attributes["url"] = empty_database_url
    await asyncio.to_thread(command.upgrade, cfg, "head")
    engine = create_async_engine(empty_database_url)
    try:
        async with engine.connect() as conn:
            columns = await conn.run_sync(
                lambda c: {col["name"] for col in inspect(c).get_columns("model_configs")}
            )
        assert "fallback_models" in columns
    finally:
        await engine.dispose()

    await asyncio.to_thread(command.downgrade, cfg, PREVISION)
    engine = create_async_engine(empty_database_url)
    try:
        async with engine.connect() as conn:
            columns = await conn.run_sync(
                lambda c: {col["name"] for col in inspect(c).get_columns("model_configs")}
            )
        assert "fallback_models" not in columns
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Final review fix F7: validate against provider models / clear on provider change
# ---------------------------------------------------------------------------


async def test_fallback_models_unknown_for_provider_rejected(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    r = await client.post(
        CFG_URL,
        json={
            "provider": "deepseek",
            "api_key": "sk-fallback-123456",
            "model": "deepseek-chat",
            "fallback_models": ["not-a-deepseek-model"],
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 400
    assert "fallback_models" in r.json()["detail"]["message"]


async def test_fallback_models_cleared_or_rejected_on_provider_change(client, admin_and_user):
    admin_tokens, _ = admin_and_user
    base = {
        "provider": "deepseek",
        "api_key": "sk-fallback-123456",
        "model": "deepseek-chat",
        "fallback_models": ["deepseek-reasoner"],
    }
    r = await client.post(CFG_URL, json=base, headers=bearer(admin_tokens))
    assert r.status_code == 200, r.json()

    # 换供应商但遗留旧 fallback 列表：拒绝
    r = await client.post(
        CFG_URL,
        json={
            "provider": "glm",
            "api_key": "sk-glm-123456",
            "model": "glm-4.6",
            "fallback_models": ["deepseek-reasoner"],
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 400

    # 换供应商且不提交旧列表：清空 fallback_models
    r = await client.post(
        CFG_URL,
        json={
            "provider": "glm",
            "api_key": "sk-glm-123456",
            "model": "glm-4.6",
        },
        headers=bearer(admin_tokens),
    )
    assert r.status_code == 200, r.json()
    assert r.json()["fallback_models"] == []
    current = (await client.get(CURRENT_URL, headers=bearer(admin_tokens))).json()
    assert current["fallback_models"] == []
