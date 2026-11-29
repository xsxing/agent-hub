"""model_config.resolve 的单元测试：合并、覆盖、回退。"""

import pytest
from agent_runtime.model_config import EffectiveConfig, ModelConfigError, merge


def test_merge_global_only():
    cfg = merge(
        {
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-g",
            "model": "deepseek-flash",
            "reasoning_effort": "high",
        },
        None,
    )
    assert cfg == EffectiveConfig("https://api.deepseek.com", "sk-g", "deepseek-flash", "high")


def test_session_override_wins():
    cfg = merge(
        {
            "base_url": "https://x",
            "api_key": "sk-g",
            "model": "deepseek-flash",
            "reasoning_effort": "high",
        },
        {"model": "deepseek-v4-pro", "reasoning_effort": "low"},
    )
    assert cfg.model == "deepseek-v4-pro" and cfg.reasoning_effort == "low"


def test_override_effort_default_falls_back_to_global():
    cfg = merge(
        {"base_url": "https://x", "api_key": "sk-g", "model": "m1", "reasoning_effort": "high"},
        {"model": "m2", "reasoning_effort": None},
    )
    assert cfg.model == "m2" and cfg.reasoning_effort == "high"


def test_override_invalid_effort_ignored():
    cfg = merge(
        {"base_url": "https://x", "api_key": "sk-g", "model": "m1", "reasoning_effort": None},
        {"reasoning_effort": "ultra"},
    )
    assert cfg.reasoning_effort is None


def test_no_key_raises(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(ModelConfigError) as exc:
        merge({"base_url": "https://x", "api_key": ""}, None)
    assert exc.value.kind == "api"


def test_backend_without_key_falls_back_to_agent_env(monkeypatch):
    """spec MUST：无库配置时 agent 回退自己的 DEEPSEEK_API_KEY（compose 只把它注入 agent）。"""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "env-key")
    cfg = merge({"base_url": "", "api_key": "", "model": "", "reasoning_effort": None}, None)
    assert cfg.api_key == "env-key"
    assert cfg.model == "deepseek-chat"
    assert cfg.base_url == "https://api.deepseek.com"
    assert cfg.reasoning_effort is None


def test_backend_key_wins_over_env(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "env-key")
    cfg = merge({"api_key": "db-key", "model": "m"}, None)
    assert cfg.api_key == "db-key"


def test_no_backend_model_falls_to_default():
    cfg = merge({"api_key": "sk-g"}, None)
    assert cfg.model == "deepseek-chat" and cfg.base_url == "https://api.deepseek.com"


def test_merge_drops_effort_when_provider_does_not_support():
    """GLM：后端声明 supports_effort=false 时，全局与会话覆盖的 effort 都必须清空。"""
    cfg = merge(
        {
            "api_key": "sk-g",
            "model": "glm-4.6",
            "reasoning_effort": "high",
            "supports_effort": False,
        },
        {"reasoning_effort": "low"},
    )
    assert cfg.reasoning_effort is None


def test_merge_keeps_effort_when_supported_or_field_absent():
    # 字段缺省（旧接口/环境变量回退）按支持处理，保持向后兼容
    cfg = merge({"api_key": "sk-g", "model": "m", "reasoning_effort": "high"}, None)
    assert cfg.reasoning_effort == "high"
    cfg = merge(
        {"api_key": "sk-g", "model": "m", "reasoning_effort": "high", "supports_effort": True},
        {"reasoning_effort": "low"},
    )
    assert cfg.reasoning_effort == "low"
