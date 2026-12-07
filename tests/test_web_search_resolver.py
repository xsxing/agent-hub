"""联网搜索 provider 选择与 Key 解析测试。"""

import pytest
from agent_runtime.framework.config import Settings
from agent_runtime.web_search.resolver import (
    deepseek_key,
    is_deepseek_chat,
    resolve_provider,
)


def _settings(**kwargs):
    return Settings(**kwargs)


def test_is_deepseek_chat_detects_provider_and_official_base_url():
    assert is_deepseek_chat("deepseek", None) is True
    assert is_deepseek_chat("DeepSeek", None) is True
    assert is_deepseek_chat("custom", "https://api.deepseek.com/v1") is True
    assert is_deepseek_chat("custom", "https://api.deepseek.com") is True
    assert is_deepseek_chat("custom", "https://api.example.com") is False
    assert is_deepseek_chat("glm", "https://open.bigmodel.cn/api/paas/v4") is False
    assert is_deepseek_chat(None, None) is False


def test_auto_deepseek_chat_uses_model_key():
    resolved = resolve_provider(
        _settings(),
        llm_provider="deepseek",
        llm_base_url="https://api.deepseek.com",
        llm_api_key="model-key",
        env={},
    )
    assert resolved is not None
    assert resolved.name == "deepseek"
    assert resolved.api_key == "model-key"


def test_auto_deepseek_chat_prefers_dedicated_search_key():
    resolved = resolve_provider(
        _settings(web_search_deepseek_api_key="dedicated"),
        llm_provider="deepseek",
        llm_api_key="model-key",
        env={},
    )
    assert resolved is not None
    assert resolved.api_key == "dedicated"


def test_auto_deepseek_chat_falls_back_to_generic_env_key():
    resolved = resolve_provider(
        _settings(),
        llm_provider="deepseek",
        llm_api_key="",
        env={"DEEPSEEK_API_KEY": "env-key"},
    )
    assert resolved is not None
    assert resolved.api_key == "env-key"


def test_auto_custom_with_official_base_url_uses_deepseek():
    resolved = resolve_provider(
        _settings(),
        llm_provider="custom",
        llm_base_url="https://api.deepseek.com/v1",
        llm_api_key="model-key",
        env={},
    )
    assert resolved is not None
    assert resolved.name == "deepseek"


def test_auto_glm_uses_tavily_when_key_present():
    resolved = resolve_provider(
        _settings(web_search_tavily_api_key="tvly"),
        llm_provider="glm",
        llm_base_url="https://open.bigmodel.cn/api/paas/v4",
        llm_api_key="glm-key",
        env={"DEEPSEEK_API_KEY": "ds-env"},
    )
    assert resolved is not None
    assert resolved.name == "tavily"
    assert resolved.api_key == "tvly"


def test_auto_glm_without_tavily_is_unavailable_even_with_deepseek_env():
    resolved = resolve_provider(
        _settings(),
        llm_provider="glm",
        llm_api_key="glm-key",
        env={"DEEPSEEK_API_KEY": "ds-env"},
    )
    assert resolved is None


def test_explicit_tavily_overrides_deepseek_chat():
    resolved = resolve_provider(
        _settings(web_search_provider="tavily", web_search_tavily_api_key="tvly"),
        llm_provider="deepseek",
        llm_api_key="model-key",
        env={},
    )
    assert resolved is not None
    assert resolved.name == "tavily"


def test_explicit_deepseek_allows_glm_with_dedicated_key():
    resolved = resolve_provider(
        _settings(
            web_search_provider="deepseek",
            web_search_deepseek_api_key="dedicated",
        ),
        llm_provider="glm",
        llm_api_key="glm-key",
        env={},
    )
    assert resolved is not None
    assert resolved.name == "deepseek"
    assert resolved.api_key == "dedicated"


def test_explicit_deepseek_does_not_reuse_glm_model_key():
    resolved = resolve_provider(
        _settings(web_search_provider="deepseek"),
        llm_provider="glm",
        llm_api_key="glm-key",
        env={},
    )
    assert resolved is None


def test_explicit_deepseek_can_use_generic_env_key():
    resolved = resolve_provider(
        _settings(web_search_provider="deepseek"),
        llm_provider="glm",
        llm_api_key="glm-key",
        env={"DEEPSEEK_API_KEY": "ds-env"},
    )
    assert resolved is not None
    assert resolved.name == "deepseek"
    assert resolved.api_key == "ds-env"


def test_missing_keys_are_unavailable():
    assert (
        resolve_provider(
            _settings(web_search_provider="tavily"),
            llm_provider="deepseek",
            llm_api_key="model-key",
            env={},
        )
        is None
    )
    assert (
        resolve_provider(
            _settings(web_search_provider="deepseek"),
            llm_provider="glm",
            llm_api_key="glm-key",
            env={},
        )
        is None
    )


def test_total_switch_off_disables_every_provider():
    resolved = resolve_provider(
        _settings(
            web_search_enabled=False,
            web_search_provider="tavily",
            web_search_tavily_api_key="tvly",
        ),
        llm_provider="deepseek",
        llm_api_key="model-key",
        env={"DEEPSEEK_API_KEY": "ds-env"},
    )
    assert resolved is None


def test_invalid_provider_raises():
    with pytest.raises(ValueError, match="AGENT_WEB_SEARCH_PROVIDER|未知"):
        resolve_provider(
            _settings(web_search_provider="bing"),
            llm_provider="deepseek",
            llm_api_key="model-key",
            env={},
        )


def test_deepseek_key_order_is_explicit_and_never_uses_glm_model_key():
    settings = _settings(web_search_deepseek_api_key="dedicated")
    assert deepseek_key(settings, is_deepseek=True, llm_api_key="model", env={}) == "dedicated"
    assert deepseek_key(_settings(), is_deepseek=False, llm_api_key="glm-key", env={}) == ""


def test_resolved_provider_includes_limits_and_base_urls():
    resolved = resolve_provider(
        _settings(
            web_search_count=3,
            web_search_max_count=9,
            web_fetch_max_chars=2048,
            web_search_timeout=7,
            web_search_tavily_api_key="tvly",
            web_search_tavily_base_url="https://tavily.example",
        ),
        llm_provider="glm",
        llm_api_key="glm-key",
        env={},
    )
    assert resolved is not None
    assert resolved.base_url == "https://tavily.example"
    assert resolved.timeout == 7
    assert resolved.default_count == 3
    assert resolved.max_count == 9
    assert resolved.fetch_max_chars == 2048


def test_session_provider_overrides_deepseek_default_to_tavily():
    resolved = resolve_provider(
        _settings(web_search_tavily_api_key="tvly"),
        llm_provider="deepseek",
        llm_base_url="https://api.deepseek.com",
        llm_api_key="model-key",
        env={},
        session_provider="tavily",
    )
    assert resolved is not None
    assert resolved.name == "tavily"
    assert resolved.api_key == "tvly"


def test_session_provider_allows_deepseek_with_glm_and_dedicated_key():
    resolved = resolve_provider(
        _settings(web_search_deepseek_api_key="dedicated"),
        llm_provider="glm",
        llm_api_key="glm-key",
        env={},
        session_provider="deepseek",
    )
    assert resolved is not None
    assert resolved.name == "deepseek"


def test_unavailable_session_provider_falls_back_to_default():
    resolved = resolve_provider(
        _settings(web_search_tavily_api_key=""),
        llm_provider="deepseek",
        llm_api_key="model-key",
        env={},
        session_provider="tavily",
    )
    assert resolved is not None
    assert resolved.name == "deepseek"


def test_available_providers_lists_both_keys():
    from agent_runtime.web_search.resolver import available_providers

    providers = available_providers(
        _settings(web_search_tavily_api_key="tvly"),
        llm_provider="deepseek",
        llm_base_url="https://api.deepseek.com",
        llm_api_key="model-key",
        env={},
    )
    assert providers == ["deepseek", "tavily"]


def test_available_providers_requires_keys():
    from agent_runtime.web_search.resolver import available_providers

    assert (
        available_providers(
            _settings(),
            llm_provider="glm",
            llm_api_key="glm-key",
            env={},
        )
        == []
    )
    assert available_providers(
        _settings(web_search_tavily_api_key="tvly"),
        llm_provider="glm",
        llm_api_key="glm-key",
        env={},
    ) == ["tavily"]
