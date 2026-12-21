"""模型调用可靠性与配额相关测试。

Task 1 覆盖错误元数据与响应模型字段；后续任务在本文件追加
ResilientGateway、Settings、QuotaGuard 的用例。
"""

import asyncio
import types
from dataclasses import replace

import httpx2
import litellm
import openai
import pytest
from agent_runtime.framework.config import ConfigError, Settings
from agent_runtime.framework.llm import (
    LitellmGateway,
    LLMConfig,
    LLMGatewayError,
    LLMResponse,
    LLMStreamEvent,
    OpenAICompatibleGateway,
    is_retryable_status,
)
from agent_runtime.framework.resilience import ResilientGateway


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


# ---------------------------------------------------------------------------
# Task 2: ResilientGateway chat (retry / timeout / fallback)
# ---------------------------------------------------------------------------


class ScriptedGateway:
    """按脚本返回或抛错的假网关；记录每次调用的配置。"""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    async def chat(self, messages, tools, config):
        self.calls.append(replace(config))
        item = self.outcomes.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def stream_chat(self, messages, tools, config):  # pragma: no cover - Task 3
        raise NotImplementedError


def _resilient(inner, **kwargs):
    defaults = dict(timeout_s=5.0, max_attempts=3, backoff_base_s=0.5, backoff_max_s=8.0)
    defaults.update(kwargs)
    return ResilientGateway(inner, **defaults)


async def test_chat_retries_retryable_error_and_counts_attempts():
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    inner = ScriptedGateway(
        [
            LLMGatewayError("api", "rate limited", status_code=429),
            LLMResponse(content="ok", model="deepseek-chat"),
        ]
    )
    gateway = _resilient(inner, sleep=fake_sleep, rng=lambda: 0.0)

    result = await gateway.chat([], None, _config())

    assert result.content == "ok"
    assert result.attempts == 2
    assert len(inner.calls) == 2
    assert sleeps == [0.5]


async def test_chat_does_not_retry_auth_error_and_skips_fallback():
    inner = ScriptedGateway([LLMGatewayError("auth", "bad key", status_code=401)])
    gateway = _resilient(inner)

    with pytest.raises(LLMGatewayError) as info:
        await gateway.chat([], None, _config(fallback_models=("backup",)))

    assert info.value.kind == "auth"
    assert len(inner.calls) == 1
    assert inner.calls[0].model == "deepseek-chat"


async def test_chat_falls_back_after_attempts_exhausted():
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    inner = ScriptedGateway(
        [
            LLMGatewayError("api", "503", status_code=503),
            LLMGatewayError("api", "503", status_code=503),
            LLMGatewayError("api", "503", status_code=503),
            LLMResponse(content="from backup", model="deepseek-reasoner"),
        ]
    )
    gateway = _resilient(inner, sleep=fake_sleep, rng=lambda: 0.0)
    config = _config(fallback_models=("deepseek-reasoner",))

    result = await gateway.chat([], None, config)

    assert result.content == "from backup"
    assert result.model == "deepseek-reasoner"
    assert result.fallback_index == 1
    assert result.attempts == 1
    assert [call.model for call in inner.calls] == [
        "deepseek-chat",
        "deepseek-chat",
        "deepseek-chat",
        "deepseek-reasoner",
    ]
    assert config.model == "deepseek-chat"
    assert config.fallback_models == ("deepseek-reasoner",)
    assert sleeps == [0.5, 1.0]


async def test_chat_backoff_respects_max_and_jitter():
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    inner = ScriptedGateway(
        [
            LLMGatewayError("api", "503", status_code=503),
            LLMGatewayError("api", "503", status_code=503),
            LLMResponse(content="ok", model="deepseek-chat"),
        ]
    )
    gateway = _resilient(
        inner,
        max_attempts=4,
        backoff_base_s=4.0,
        backoff_max_s=5.0,
        sleep=fake_sleep,
        rng=lambda: 0.5,
    )

    await gateway.chat([], None, _config())
    # 第一次 4*1 上限内 + jitter 0.5；第二次 4*2=8 被上限 5 截断 + jitter 0.5
    assert sleeps == [4.5, 5.5]


async def test_chat_backoff_respects_retry_after():
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    inner = ScriptedGateway(
        [
            LLMGatewayError("api", "429", status_code=429, retry_after=2.0),
            LLMResponse(content="ok", model="deepseek-chat"),
        ]
    )
    gateway = _resilient(inner, sleep=fake_sleep, rng=lambda: 0.0)

    await gateway.chat([], None, _config())
    assert sleeps == [2.0]


async def test_chat_timeout_retries_then_raises_timeout():
    class SlowGateway(ScriptedGateway):
        async def chat(self, messages, tools, config):
            self.calls.append(config)
            await asyncio.sleep(1.0)

    inner = SlowGateway([])
    gateway = _resilient(inner, timeout_s=0.01, max_attempts=2, rng=lambda: 0.0)

    with pytest.raises(LLMGatewayError) as info:
        await gateway.chat([], None, _config())

    assert info.value.kind == "timeout"
    assert info.value.retryable is True
    assert len(inner.calls) == 2


async def test_chat_non_retryable_error_does_not_retry_or_fallback():
    inner = ScriptedGateway([LLMGatewayError("api", "bad request", status_code=400)])
    gateway = _resilient(inner)

    with pytest.raises(LLMGatewayError) as info:
        await gateway.chat([], None, _config(fallback_models=("backup",)))

    assert info.value.status_code == 400
    assert len(inner.calls) == 1


async def test_chat_candidate_configs_skip_primary_and_duplicates():
    inner = ScriptedGateway(
        [
            LLMGatewayError("network", "down"),
            LLMResponse(content="ok", model="backup"),
        ]
    )
    gateway = _resilient(inner, max_attempts=1, rng=lambda: 0.0)
    config = _config(fallback_models=("deepseek-chat", "backup", "backup"))

    result = await gateway.chat([], None, config)

    assert result.model == "backup"
    assert [call.model for call in inner.calls] == ["deepseek-chat", "backup"]


# ---------------------------------------------------------------------------
# Task 3: ResilientGateway streaming semantics
# ---------------------------------------------------------------------------


class StreamScriptedGateway:
    """异步生成器假网关：每个脚本项是一串事件/异常。"""

    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.calls = []
        self.closed = False

    async def chat(self, messages, tools, config):  # pragma: no cover - Task 2 覆盖
        raise NotImplementedError

    async def stream_chat(self, messages, tools, config):
        self.calls.append(replace(config))
        script = self.scripts.pop(0)
        try:
            for item in script:
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            self.closed = True


class SlowStreamGateway:
    """首个事件前挂起的假网关，用于验证超时重试与迭代器关闭。"""

    def __init__(self):
        self.calls = []
        self.closed = False

    async def chat(self, messages, tools, config):
        raise NotImplementedError

    async def stream_chat(self, messages, tools, config):
        self.calls.append(replace(config))
        try:
            await asyncio.sleep(1.0)
            yield LLMStreamEvent(text="late")
        finally:
            self.closed = True


async def _collect_stream(gateway, config):
    return [event async for event in gateway.stream_chat([], None, config)]


async def test_stream_retries_before_first_event_and_falls_back():
    inner = StreamScriptedGateway(
        [
            [LLMGatewayError("api", "503", status_code=503)],
            [
                LLMStreamEvent(text="hi"),
                LLMStreamEvent(response=LLMResponse(content="hi")),
            ],
        ]
    )
    gateway = _resilient(inner, max_attempts=1, rng=lambda: 0.0)

    events = await _collect_stream(gateway, _config(fallback_models=("backup",)))

    assert [e.text for e in events if e.text] == ["hi"]
    assert [call.model for call in inner.calls] == ["deepseek-chat", "backup"]
    final = events[-1].response
    assert final is not None
    assert final.model == "backup"
    assert final.fallback_index == 1
    assert final.attempts == 1


async def test_stream_does_not_retry_after_emitting_text():
    inner = StreamScriptedGateway(
        [
            [
                LLMStreamEvent(text="he"),
                LLMGatewayError("network", "connection dropped"),
            ],
            [LLMStreamEvent(text="should not be used")],
        ]
    )
    gateway = _resilient(inner, max_attempts=3, rng=lambda: 0.0)
    seen = []

    with pytest.raises(LLMGatewayError) as info:
        async for event in gateway.stream_chat([], None, _config(fallback_models=("backup",))):
            if event.text:
                seen.append(event.text)

    assert info.value.kind == "network"
    assert seen == ["he"]
    assert len(inner.calls) == 1


async def test_stream_timeout_before_first_event_retries_and_closes():
    inner = SlowStreamGateway()
    gateway = _resilient(inner, timeout_s=0.01, max_attempts=2, rng=lambda: 0.0)

    with pytest.raises(LLMGatewayError) as info:
        await _collect_stream(gateway, _config())

    assert info.value.kind == "timeout"
    assert len(inner.calls) == 2
    assert inner.closed is True


async def test_stream_sets_model_and_attempt_metadata_on_final_response():
    inner = StreamScriptedGateway(
        [
            [LLMGatewayError("network", "blip")],
            [
                LLMStreamEvent(text="ok"),
                LLMStreamEvent(response=LLMResponse(content="ok")),
            ],
        ]
    )
    gateway = _resilient(inner, max_attempts=3, rng=lambda: 0.0)

    events = await _collect_stream(gateway, _config())

    final = events[-1].response
    assert final is not None
    assert final.model == "deepseek-chat"
    assert final.attempts == 2
    assert final.fallback_index == 0


async def test_stream_empty_success_is_error():
    inner = StreamScriptedGateway([[]])
    gateway = _resilient(inner, max_attempts=2, rng=lambda: 0.0)

    with pytest.raises(LLMGatewayError) as info:
        await _collect_stream(gateway, _config())

    assert info.value.kind == "api"
    assert info.value.retryable is False
    assert len(inner.calls) == 1


# ---------------------------------------------------------------------------
# Task 4: Settings reliability config
# ---------------------------------------------------------------------------


_LLM_ENV_NAMES = (
    "AGENT_LLM_TIMEOUT_SECONDS",
    "AGENT_LLM_MAX_ATTEMPTS",
    "AGENT_LLM_BACKOFF_BASE_SECONDS",
    "AGENT_LLM_BACKOFF_MAX_SECONDS",
    "AGENT_LLM_FALLBACK_ENABLED",
    "AGENT_QUOTA_ENFORCEMENT_ENABLED",
)


def test_settings_llm_defaults(monkeypatch):
    for name in _LLM_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    settings = Settings.from_env()
    assert settings.llm_timeout_seconds == 60.0
    assert settings.llm_max_attempts == 3
    assert settings.llm_backoff_base_seconds == 0.5
    assert settings.llm_backoff_max_seconds == 8.0
    assert settings.llm_fallback_enabled is True
    assert settings.quota_enforcement_enabled is True


def test_settings_llm_env_overrides(monkeypatch):
    monkeypatch.setenv("AGENT_LLM_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setenv("AGENT_LLM_MAX_ATTEMPTS", "5")
    monkeypatch.setenv("AGENT_LLM_BACKOFF_BASE_SECONDS", "0.25")
    monkeypatch.setenv("AGENT_LLM_BACKOFF_MAX_SECONDS", "4")
    monkeypatch.setenv("AGENT_LLM_FALLBACK_ENABLED", "false")
    monkeypatch.setenv("AGENT_QUOTA_ENFORCEMENT_ENABLED", "0")
    settings = Settings.from_env()
    assert settings.llm_timeout_seconds == 12.5
    assert settings.llm_max_attempts == 5
    assert settings.llm_backoff_base_seconds == 0.25
    assert settings.llm_backoff_max_seconds == 4.0
    assert settings.llm_fallback_enabled is False
    assert settings.quota_enforcement_enabled is False


@pytest.mark.parametrize(
    "name, value",
    [
        ("AGENT_LLM_MAX_ATTEMPTS", "0"),
        ("AGENT_LLM_MAX_ATTEMPTS", "11"),
        ("AGENT_LLM_TIMEOUT_SECONDS", "-1"),
        ("AGENT_LLM_FALLBACK_ENABLED", "maybe"),
        ("AGENT_QUOTA_ENFORCEMENT_ENABLED", "maybe"),
    ],
)
def test_settings_llm_env_invalid(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError):
        Settings.from_env()


# ---------------------------------------------------------------------------
# Final review fixes F9/F10
# ---------------------------------------------------------------------------


async def test_chat_retry_after_is_capped_by_backoff_max():
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    inner = ScriptedGateway(
        [
            LLMGatewayError("api", "429", status_code=429, retry_after=100.0),
            LLMResponse(content="ok", model="deepseek-chat"),
        ]
    )
    gateway = _resilient(
        inner,
        max_attempts=2,
        backoff_base_s=0.5,
        backoff_max_s=8.0,
        sleep=fake_sleep,
        rng=lambda: 0.0,
    )

    await gateway.chat([], None, _config())
    assert sleeps == [8.0]


async def test_litellm_stream_fallback_model_is_raw_config_model(monkeypatch):
    class FakeStream:
        def __init__(self):
            self._chunks = iter(
                [
                    types.SimpleNamespace(
                        choices=[
                            types.SimpleNamespace(
                                delta=types.SimpleNamespace(
                                    content="hi", reasoning_content=None, tool_calls=None
                                )
                            )
                        ],
                        usage=None,
                    )
                ]
            )

        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                return next(self._chunks)
            except StopIteration:
                raise StopAsyncIteration from None

    async def fake_acompletion(**kwargs):
        return FakeStream()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    events = [event async for event in LitellmGateway().stream_chat([], None, _config())]
    final = events[-1].response
    assert final is not None
    assert final.model == "deepseek-chat"
