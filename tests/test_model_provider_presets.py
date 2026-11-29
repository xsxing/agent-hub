"""供应商预设目录与 provider 推导的单元测试。"""

import pytest
from hub_server.model_config import PROVIDER_PRESETS, derive_provider


def test_presets_have_three_providers():
    assert set(PROVIDER_PRESETS) == {"deepseek", "glm", "custom"}


def test_preset_urls_and_flags():
    assert PROVIDER_PRESETS["deepseek"]["base_url"] == "https://api.deepseek.com"
    assert PROVIDER_PRESETS["deepseek"]["supports_effort"] is True
    assert PROVIDER_PRESETS["glm"]["base_url"] == "https://open.bigmodel.cn/api/paas/v4"
    assert PROVIDER_PRESETS["glm"]["supports_effort"] is False
    assert PROVIDER_PRESETS["custom"]["supports_effort"] is True


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://api.deepseek.com", "deepseek"),
        ("https://api.deepseek.com/", "deepseek"),
        ("  https://api.deepseek.com/v1  ", "deepseek"),
        ("https://open.bigmodel.cn/api/paas/v4", "glm"),
        ("https://open.bigmodel.cn/api/paas/v4/", "glm"),
        ("https://example.com/v1", "custom"),
        ("", "custom"),
        (None, "custom"),
    ],
)
def test_derive_provider(url, expected):
    assert derive_provider(url) == expected


def test_derive_provider_host_is_case_insensitive():
    assert derive_provider("HTTPS://API.DEEPSEEK.COM") == "deepseek"
