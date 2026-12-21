"""模型调用可靠性与配额相关测试。

Task 1 覆盖错误元数据与响应模型字段；后续任务在本文件追加
ResilientGateway、Settings、QuotaGuard 的用例。
"""

import types

import httpx2
import litellm
import openai
import pytest
from agent_runtime.framework.llm import (
    LitellmGateway,
    LLMConfig,
    LLMGatewayError,
    LLMResponse,
    OpenAICompatibleGateway,
    is_retryable_status,
)


def _config(**overrides):
    base = dict(
        provider="deepseek",
        base_url="https://api.deepseek.com",
        api_key="sk-test-secret",
        model="deepseek-chat",
    )
    base.update(overrides)
    return LLMConfig(**base)


def _response(content="ok", *, model="deepseek-chat", usage=None):
    message = types.SimpleNamespace(content=content, tool_calls=None)
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(message=message)],
        usage=usage,
        model=model,
    )


def _fake_httpx_request():
    return httpx2.Request("POST", "https://api.deepseek.com/chat/completions")


def _fake_httpx_response(status=401):
    return httpx2.Response(status, request=_fake_httpx_request())


# ---------------------------------------------------------------------------
# LLMGatewayError retry metadata
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"kind": "api", "status_code": 429}, True),
        ({"kind": "api", "status_code": 500}, True),
        ({"kind": "api", "status_code": 503}, True),
        ({"kind": "api", "status_code": 400}, False),
        ({"kind": "auth", "status_code": 401}, False),
        ({"kind": "network"}, True),
        ({"kind": "timeout"}, True),
        ({"kind": "api"}, False),
    ],
)
def test_gateway_error_retryable_defaults(kwargs, expected):
    err = LLMGatewayError(kwargs.pop("kind"), "boom", **kwargs)
    assert err.retryable is expected


def test_gateway_error_explicit_retryable_overrides_default():
    err = LLMGatewayError("api", "boom", status_code=429, retryable=False)
    assert err.retryable is False
    assert err.status_code == 429


def test_is_retryable_status():
    assert is_retryable_status(429)
    assert is_retryable_status(502)
    assert not is_retryable_status(400)
    assert not is_retryable_status(None)


# ---------------------------------------------------------------------------
# Gateways attach status_code and retryable
# ---------------------------------------------------------------------------


async def test_litellm_rate_limit_error_is_retryable(monkeypatch):
    async def raise_error(**kwargs):
        raise litellm.RateLimitError("limited", "openai", "glm-4.6")

    monkeypatch.setattr(litellm, "acompletion", raise_error)

    with pytest.raises(LLMGatewayError) as info:
        await LitellmGateway().chat([], None, _config(provider="glm", model="glm-4.6"))
    assert info.value.kind == "api"
    assert info.value.status_code == 429
    assert info.value.retryable is True


async def test_litellm_auth_error_is_not_retryable(monkeypatch):
    async def raise_error(**kwargs):
        raise litellm.AuthenticationError("bad key", "deepseek", "deepseek-chat")

    monkeypatch.setattr(litellm, "acompletion", raise_error)

    with pytest.raises(LLMGatewayError) as info:
        await LitellmGateway().chat([], None, _config())
    assert info.value.kind == "auth"
    assert info.value.status_code == 401
    assert info.value.retryable is False


async def test_openai_rate_limit_error_is_retryable(monkeypatch):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.chat = types.SimpleNamespace(
                completions=types.SimpleNamespace(create=self._create)
            )

        async def _create(self, **kwargs):
            raise openai.RateLimitError("limited", response=_fake_httpx_response(429), body=None)

    monkeypatch.setattr(openai, "AsyncOpenAI", FakeClient)

    with pytest.raises(LLMGatewayError) as info:
        await OpenAICompatibleGateway().chat([], None, _config())
    assert info.value.status_code == 429
    assert info.value.retryable is True


async def test_litellm_response_includes_model(monkeypatch):
    async def fake(**kwargs):
        return _response("ok", model="deepseek-v4-pro")

    monkeypatch.setattr(litellm, "acompletion", fake)
    result = await LitellmGateway().chat([], None, _config())
    assert result.model == "deepseek-v4-pro"


async def test_openai_response_includes_model(monkeypatch):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.chat = types.SimpleNamespace(
                completions=types.SimpleNamespace(create=self._create)
            )

        async def _create(self, **kwargs):
            return _response("ok", model="glm-4.6")

    monkeypatch.setattr(openai, "AsyncOpenAI", FakeClient)
    result = await OpenAICompatibleGateway().chat(
        [], None, _config(provider="glm", base_url="https://example.test", model="glm-4.6")
    )
    assert result.model == "glm-4.6"


async def test_parse_error_is_not_retryable(monkeypatch):
    async def fake(**kwargs):
        bad_call = types.SimpleNamespace(
            id="call_1",
            function=types.SimpleNamespace(name="x", arguments="[bad"),
        )
        message = types.SimpleNamespace(content="", tool_calls=[bad_call])
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=message)],
            usage=None,
            model="deepseek-chat",
        )

    monkeypatch.setattr(litellm, "acompletion", fake)
    with pytest.raises(LLMGatewayError) as info:
        await LitellmGateway().chat([], None, _config())
    assert info.value.retryable is False


def test_llm_config_and_response_new_fields():
    cfg = _config(fallback_models=("deepseek-reasoner",), timeout_s=12.5)
    assert cfg.fallback_models == ("deepseek-reasoner",)
    assert cfg.timeout_s == 12.5
    resp = LLMResponse(content="x", model="m", attempts=2, fallback_index=1)
    assert (resp.model, resp.attempts, resp.fallback_index) == ("m", 2, 1)
