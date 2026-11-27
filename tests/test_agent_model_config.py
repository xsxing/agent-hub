"""model_config.resolve 的单元测试：合并、覆盖、回退。"""

import pytest

from agent.model_config import EffectiveConfig, ModelConfigError, merge


def test_merge_global_only():
    cfg = merge({"base_url": "https://api.deepseek.com", "api_key": "sk-g",
                 "model": "deepseek-flash", "reasoning_effort": "high"}, None)
    assert cfg == EffectiveConfig("https://api.deepseek.com", "sk-g", "deepseek-flash", "high")


def test_session_override_wins():
    cfg = merge(
        {"base_url": "https://x", "api_key": "sk-g", "model": "deepseek-flash", "reasoning_effort": "high"},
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


def test_no_key_raises():
    with pytest.raises(ModelConfigError) as exc:
        merge({"base_url": "https://x", "api_key": ""}, None)
    assert exc.value.kind == "api"


def test_no_backend_model_falls_to_default():
    cfg = merge({"api_key": "sk-g"}, None)
    assert cfg.model == "deepseek-chat" and cfg.base_url == "https://api.deepseek.com"
