"""模型网关单测：供应商映射、工具解析、错误归类与用量指标（全程 mock）。

覆盖 LitellmGateway（主实现）与 OpenAICompatibleGateway（兜底实现），
不发任何真实网络请求。
"""

import types

import httpx2
import litellm
import openai
import pytest
from agent_runtime.framework.llm import (
    FakeGateway,
    LitellmGateway,
    LLMConfig,
    LLMGatewayError,
    LLMResponse,
    OpenAICompatibleGateway,
    provider_cache_capability,
)

# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------


def _tool_call(call_id: str, name: str, arguments):
    return types.SimpleNamespace(
        id=call_id,
        function=types.SimpleNamespace(name=name, arguments=arguments),
    )


def _response(content="", tool_calls=None, usage=None):
    message = types.SimpleNamespace(content=content, tool_calls=tool_calls)
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(message=message)],
        usage=usage,
    )


def _usage(prompt_tokens=10, completion_tokens=5, total_tokens=15):
    return types.SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
    )


def _usage_with(**fields):
    """在基础用量上附加供应商专有字段（缓存用量等）。"""
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    usage.update(fields)
    return types.SimpleNamespace(**usage)


def _pricing(**overrides):
    """构造 litellm model_cost 条目，默认包含缓存读价格。"""
    info = {
        "input_cost_per_token": 1e-6,
        "output_cost_per_token": 2e-6,
        "cache_read_input_token_cost": 1e-7,
        "cache_creation_input_token_cost": 0.0,
    }
    info.update(overrides)
    return info


def _config(
    provider="deepseek",
    *,
    base_url="https://api.deepseek.com",
    model="deepseek-chat",
    reasoning_effort=None,
    temperature=0.3,
    supports_effort=True,
    api_key="sk-test-secret",
):
    return LLMConfig(
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model=model,
        reasoning_effort=reasoning_effort,
        temperature=temperature,
        supports_effort=supports_effort,
    )


def _fake_httpx_request():
    return httpx2.Request("POST", "https://api.deepseek.com/chat/completions")


def _fake_httpx_response(status=401):
    return httpx2.Response(status, request=_fake_httpx_request())


def _const(value):
    """构造一个返回固定响应的 async completion 替身。"""

    async def fake(**kwargs):
        return value

    return fake


def _record(seen):
    """构造一个记录入参并返回固定响应的 async completion 替身。"""

    async def fake(**kwargs):
        seen.update(kwargs)
        return _response("ok")

    return fake


# ---------------------------------------------------------------------------
# LitellmGateway：供应商映射
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "provider, base_url, model, expected_model, expect_api_base",
    [
        ("deepseek", "https://api.deepseek.com", "deepseek-chat", "deepseek/deepseek-chat", False),
        ("glm", "https://open.bigmodel.cn/api/paas/v4", "glm-4.6", "openai/glm-4.6", True),
        ("custom", "https://llm.example.com/v1", "my-model", "openai/my-model", True),
    ],
)
async def test_litellm_provider_mapping(
    monkeypatch, provider, base_url, model, expected_model, expect_api_base
):
    """三种 provider 的模型前缀与 api_base 映射符合约定。"""
    seen = {}

    async def fake_completion(**kwargs):
        seen.update(kwargs)
        return _response("ok")

    monkeypatch.setattr(litellm, "acompletion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.01)

    cfg = _config(provider, base_url=base_url, model=model)
    result = await LitellmGateway().chat([{"role": "user", "content": "hi"}], None, cfg)

    assert result.content == "ok"
    assert seen["model"] == expected_model
    assert seen["api_key"] == cfg.api_key
    assert seen["temperature"] == 0.3
    if expect_api_base:
        assert seen["api_base"] == base_url
    else:
        assert "api_base" not in seen


async def test_litellm_model_already_prefixed_is_not_doubled(monkeypatch):
    """模型名已带相同前缀时不再重复拼接（防御性行为）。"""
    seen = {}
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _record(seen),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    cfg = _config(provider="glm", base_url="https://glm.example/v4", model="openai/glm-4.6")
    await LitellmGateway().chat([], None, cfg)
    assert seen["model"] == "openai/glm-4.6"


# ---------------------------------------------------------------------------
# LitellmGateway：思考等级与工具参数
# ---------------------------------------------------------------------------


async def test_litellm_sends_effort_when_supported(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _record(seen),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    cfg = _config(reasoning_effort="high", supports_effort=True)
    await LitellmGateway().chat([], None, cfg)
    assert seen["reasoning_effort"] == "high"


@pytest.mark.parametrize(
    "effort, supports_effort",
    [
        ("high", False),  # GLM 等不支持思考等级的供应商
        (None, True),  # 未配置
        ("medium", True),  # 不在合法集合内
    ],
)
async def test_litellm_omits_effort_when_not_applicable(monkeypatch, effort, supports_effort):
    seen = {}
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _record(seen),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    cfg = _config(reasoning_effort=effort, supports_effort=supports_effort)
    await LitellmGateway().chat([], None, cfg)
    assert "reasoning_effort" not in seen


async def test_litellm_passes_tools_and_tool_choice(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _record(seen),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    tools = [{"type": "function", "function": {"name": "add", "parameters": {}}}]
    await LitellmGateway().chat([], tools, _config())
    assert seen["tools"] == tools
    assert seen["tool_choice"] == "auto"


async def test_litellm_omits_tools_when_empty(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _record(seen),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    await LitellmGateway().chat([], [], _config())
    assert "tools" not in seen
    assert "tool_choice" not in seen


# ---------------------------------------------------------------------------
# LitellmGateway：响应解析
# ---------------------------------------------------------------------------


async def test_litellm_parses_tool_calls(monkeypatch):
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _const(
            _response(
                content="我先查一下",
                tool_calls=[_tool_call("call_1", "create_resume", '{"title": "x"}')],
            )
        ),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = await LitellmGateway().chat([], None, _config())
    assert result.content == "我先查一下"
    assert result.tool_calls == [
        {"name": "create_resume", "arguments": {"title": "x"}, "id": "call_1"}
    ]


async def test_litellm_invalid_tool_arguments_raises_api_error(monkeypatch):
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _const(_response(tool_calls=[_tool_call("call_2", "add", "{not json}")])),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    with pytest.raises(LLMGatewayError) as info:
        await LitellmGateway().chat([], None, _config())
    assert info.value.kind == "api"
    assert "tool_calls" in str(info.value)


async def test_litellm_empty_choices_raises_api_error(monkeypatch):
    response = _response("")
    response.choices = []
    monkeypatch.setattr(litellm, "acompletion", _const(response))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    with pytest.raises(LLMGatewayError) as info:
        await LitellmGateway().chat([], None, _config())
    assert info.value.kind == "api"


# ---------------------------------------------------------------------------
# LitellmGateway：用量 / 成本 / 耗时
# ---------------------------------------------------------------------------


async def test_litellm_reports_usage_cost_and_latency(monkeypatch):
    monkeypatch.setattr(litellm, "acompletion", _const(_response("ok", usage=_usage())))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0123)

    result = await LitellmGateway().chat([], None, _config())
    assert result.usage == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
    }
    assert result.cost == 0.0123
    assert result.latency_ms is not None and result.latency_ms >= 0


async def test_litellm_cost_failure_is_none_but_usage_kept(monkeypatch):
    monkeypatch.setattr(litellm, "acompletion", _const(_response("ok", usage=_usage())))

    def boom(*args, **kwargs):
        raise ValueError("no pricing info")

    monkeypatch.setattr(litellm, "completion_cost", boom)

    result = await LitellmGateway().chat([], None, _config())
    assert result.cost is None
    assert result.usage["total_tokens"] == 15


async def test_litellm_missing_usage_is_none(monkeypatch):
    monkeypatch.setattr(litellm, "acompletion", _const(_response("ok")))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = await LitellmGateway().chat([], None, _config())
    assert result.usage is None


# ---------------------------------------------------------------------------
# 缓存用量归一化
# ---------------------------------------------------------------------------


async def test_litellm_extracts_deepseek_cache_usage(monkeypatch):
    """DeepSeek 顶层 prompt_cache_hit/miss_tokens 归一化为 cache_* 字段。"""
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _const(
            _response(
                "ok",
                usage=_usage_with(
                    prompt_cache_hit_tokens=100,
                    prompt_cache_miss_tokens=900,
                ),
            )
        ),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = await LitellmGateway().chat([], None, _config())
    assert result.usage == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "cache_hit_tokens": 100,
        "cache_miss_tokens": 900,
    }


async def test_litellm_extracts_openai_nested_cached_tokens(monkeypatch):
    """OpenAI prompt_tokens_details.cached_tokens 映射为 cache_hit_tokens。"""
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _const(
            _response(
                "ok",
                usage=_usage_with(prompt_tokens_details=types.SimpleNamespace(cached_tokens=300)),
            )
        ),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = await LitellmGateway().chat([], None, _config())
    assert result.usage["cache_hit_tokens"] == 300
    assert "cache_miss_tokens" not in result.usage
    assert "cache_write_tokens" not in result.usage


async def test_litellm_extracts_top_level_cached_tokens_from_dict_usage(monkeypatch):
    """兼容 dict 形状的顶层 cached_tokens。"""
    usage = {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "cached_tokens": 250,
    }
    monkeypatch.setattr(litellm, "acompletion", _const(_response("ok", usage=usage)))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = await LitellmGateway().chat([], None, _config())
    assert result.usage["cache_hit_tokens"] == 250
    assert "cache_miss_tokens" not in result.usage


async def test_litellm_extracts_cache_read_and_creation_tokens(monkeypatch):
    """litellm / Anthropic 形状映射为 cache_hit_tokens 与 cache_write_tokens。"""
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _const(
            _response(
                "ok",
                usage=_usage_with(
                    cache_read_input_tokens=120,
                    cache_creation_input_tokens=30,
                ),
            )
        ),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = await LitellmGateway().chat([], None, _config())
    assert result.usage["cache_hit_tokens"] == 120
    assert result.usage["cache_write_tokens"] == 30
    assert "cache_miss_tokens" not in result.usage


async def test_litellm_omits_absent_cache_fields(monkeypatch):
    """供应商未上报缓存用量时不输出任何 cache_* 键，也不补零。"""
    monkeypatch.setattr(litellm, "acompletion", _const(_response("ok", usage=_usage())))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = await LitellmGateway().chat([], None, _config())
    assert set(result.usage) == {"prompt_tokens", "completion_tokens", "total_tokens"}


async def test_cache_usage_sync_and_stream_parity(monkeypatch):
    """同步与流式使用同一提取逻辑；流式以最后一个 usage 分片为准。"""
    usage = _usage_with(
        prompt_cache_hit_tokens=100,
        prompt_cache_miss_tokens=900,
    )
    monkeypatch.setattr(litellm, "acompletion", _const(_response("ok", usage=usage)))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)
    sync_result = await LitellmGateway().chat([], None, _config())

    stale = _usage_with(prompt_cache_hit_tokens=10, prompt_cache_miss_tokens=90)
    _install_litellm_stream(
        monkeypatch,
        [_stream_factory([_text_chunk("ok"), _usage_chunk(stale), _usage_chunk(usage)])],
    )
    events = await _collect(LitellmGateway().stream_chat([], None, _config()))
    stream_result = events[-1].response

    assert stream_result.usage == sync_result.usage
    assert stream_result.usage["cache_hit_tokens"] == 100
    assert stream_result.usage["cache_miss_tokens"] == 900


# ---------------------------------------------------------------------------
# 供应商缓存能力分类与无缓存参数
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "provider, model, expected",
    [
        ("deepseek", None, "auto"),
        ("deepseek", "deepseek-chat", "auto"),
        ("openai", "gpt-4o", "auto"),
        ("custom", "gpt-4o", "auto"),
        ("custom", "o1-mini", "auto"),
        ("custom", "o3-mini", "auto"),
        ("custom", "o4-mini", "auto"),
        ("custom", "deepseek-chat", "auto"),
        ("custom", "openai/gpt-4o", "auto"),
        ("glm", "glm-4.6", "unknown"),
        ("glm", "gpt-4o", "unknown"),
        ("custom", "my-model", "unknown"),
        (None, None, "unknown"),
        ("anthropic", "claude-3-5-sonnet-latest", "explicit"),
        ("claude", None, "explicit"),
    ],
)
def test_provider_cache_capability_mapping(provider, model, expected):
    assert provider_cache_capability(provider, model) == expected


@pytest.mark.parametrize(
    "provider, model, base_url",
    [
        ("deepseek", "deepseek-chat", "https://api.deepseek.com"),
        ("custom", "gpt-4o", "https://llm.example.com/v1"),
        ("glm", "glm-4.6", "https://open.bigmodel.cn/api/paas/v4"),
    ],
)
async def test_gateway_never_sends_cache_params(monkeypatch, provider, model, base_url):
    """无论能力分类为何，请求参数都不包含 cache_control 等缓存键。"""
    seen = {}
    monkeypatch.setattr(litellm, "acompletion", _record(seen))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    cfg = _config(provider, base_url=base_url, model=model)
    await LitellmGateway().chat([], None, cfg)
    assert [key for key in seen if "cache" in key.lower()] == []


# ---------------------------------------------------------------------------
# 成本口径：cache_aware / upper_bound / 不可得
# ---------------------------------------------------------------------------


async def test_cost_basis_cache_aware(monkeypatch):
    """定价含缓存读价格时按缓存价计算并标记 cache_aware。"""
    monkeypatch.setitem(litellm.model_cost, "deepseek/deepseek-chat", _pricing())
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _const(
            _response(
                "ok",
                usage=_usage_with(
                    prompt_tokens=1000,
                    completion_tokens=100,
                    total_tokens=1100,
                    prompt_cache_hit_tokens=400,
                    prompt_cache_miss_tokens=600,
                ),
            )
        ),
    )
    # 非缓存估算故意返回一个明显不同的值，证明走的是缓存价路径。
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 9.9)

    result = await LitellmGateway().chat([], None, _config())
    assert result.cost_basis == "cache_aware"
    assert result.cost == pytest.approx(0.00084)


async def test_cost_basis_upper_bound_when_cache_price_missing(monkeypatch):
    """缺少缓存价格时沿用原成本估算并标记 upper_bound。"""
    monkeypatch.setitem(
        litellm.model_cost,
        "deepseek/deepseek-chat",
        _pricing(cache_read_input_token_cost=None),
    )
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _const(
            _response(
                "ok",
                usage=_usage_with(
                    prompt_cache_hit_tokens=400,
                    prompt_cache_miss_tokens=600,
                ),
            )
        ),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.42)

    result = await LitellmGateway().chat([], None, _config())
    assert result.cost == 0.42
    assert result.cost_basis == "upper_bound"


async def test_cost_basis_none_without_cache_usage(monkeypatch):
    """没有缓存 token 时 cost_basis 为 None。"""
    monkeypatch.setattr(litellm, "acompletion", _const(_response("ok", usage=_usage())))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.1)

    result = await LitellmGateway().chat([], None, _config())
    assert result.cost == 0.1
    assert result.cost_basis is None


async def test_cost_basis_upper_bound_when_cost_unavailable(monkeypatch):
    """有缓存 token 但定价与成本都不可得时，cost 为 None、口径仍为 upper_bound。"""
    cfg = _config(model="cache-test-model")  # 不在 litellm.model_cost 中

    def boom(*args, **kwargs):
        raise ValueError("no pricing info")

    monkeypatch.setattr(
        litellm,
        "acompletion",
        _const(
            _response(
                "ok",
                usage=_usage_with(
                    prompt_cache_hit_tokens=100,
                    prompt_cache_miss_tokens=900,
                ),
            )
        ),
    )
    monkeypatch.setattr(litellm, "completion_cost", boom)

    result = await LitellmGateway().chat([], None, cfg)
    assert result.cost is None
    assert result.cost_basis == "upper_bound"


async def test_stream_cost_basis_cache_aware(monkeypatch):
    """流式路径同样按缓存价计算成本并标记 cache_aware。"""
    monkeypatch.setitem(litellm.model_cost, "deepseek/deepseek-chat", _pricing())
    usage = _usage_with(
        prompt_tokens=1000,
        completion_tokens=100,
        total_tokens=1100,
        prompt_cache_hit_tokens=400,
        prompt_cache_miss_tokens=600,
    )
    _install_litellm_stream(
        monkeypatch,
        [_stream_factory([_text_chunk("ok"), _usage_chunk(usage)])],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda **kwargs: 9.9)

    events = await _collect(LitellmGateway().stream_chat([], None, _config()))
    response = events[-1].response
    assert response.usage["cache_hit_tokens"] == 400
    assert response.cost_basis == "cache_aware"
    assert response.cost == pytest.approx(0.00084)


async def test_stream_cost_basis_upper_bound(monkeypatch):
    """流式路径缺少缓存价格时，保留原成本估算并标记 upper_bound。"""
    monkeypatch.setitem(
        litellm.model_cost,
        "deepseek/deepseek-chat",
        _pricing(cache_read_input_token_cost=None),
    )
    usage = _usage_with(
        prompt_cache_hit_tokens=400,
        prompt_cache_miss_tokens=600,
    )
    _install_litellm_stream(
        monkeypatch,
        [_stream_factory([_text_chunk("ok"), _usage_chunk(usage)])],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda **kwargs: 0.42)

    events = await _collect(LitellmGateway().stream_chat([], None, _config()))
    response = events[-1].response
    assert response.cost == 0.42
    assert response.cost_basis == "upper_bound"


# ---------------------------------------------------------------------------
# LitellmGateway：错误归类
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc, expected_kind",
    [
        (litellm.AuthenticationError("bad key", "deepseek", "deepseek-chat"), "auth"),
        (
            litellm.PermissionDeniedError(
                "forbidden", "openai", "glm-4.6", response=_fake_httpx_response(403)
            ),
            "auth",
        ),
        (litellm.APIConnectionError("down", "openai", "glm-4.6"), "network"),
        (litellm.Timeout("slow", "deepseek-chat", "deepseek"), "network"),
        (litellm.RateLimitError("limited", "openai", "glm-4.6"), "api"),
        (ValueError("unexpected"), "api"),
    ],
)
async def test_litellm_error_classification(monkeypatch, exc, expected_kind):
    async def raise_error(**kwargs):
        raise exc

    monkeypatch.setattr(litellm, "acompletion", raise_error)

    with pytest.raises(LLMGatewayError) as info:
        await LitellmGateway().chat([], None, _config())
    assert info.value.kind == expected_kind


async def test_litellm_error_message_does_not_leak_api_key(monkeypatch):
    key = "sk-super-secret-value"

    async def raise_error(**kwargs):
        raise litellm.AuthenticationError(f"bad credential {key}", "deepseek", "deepseek-chat")

    monkeypatch.setattr(litellm, "acompletion", raise_error)

    with pytest.raises(LLMGatewayError) as info:
        await LitellmGateway().chat([], None, _config(api_key=key))
    assert key not in str(info.value)
    assert "***" in str(info.value)


# ---------------------------------------------------------------------------
# OpenAICompatibleGateway
# ---------------------------------------------------------------------------


class _FakeClient:
    """替代 openai.OpenAI：记录构造参数与 create 入参。"""

    def __init__(self, response=None, error=None, seen=None, client_args=None):
        self._response = response
        self._error = error
        self.seen = seen if seen is not None else {}
        self.client_args = client_args if client_args is not None else {}
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.seen.update(kwargs)
        if self._error is not None:
            raise self._error
        return self._response


def _install_fake_openai(monkeypatch, *, response=None, error=None, seen=None, captured=None):
    captured = captured if captured is not None else {}
    holder = {}

    def fake_openai(**kwargs):
        captured.update(kwargs)
        holder["client"] = _FakeClient(response=response, error=error, seen=seen)
        return holder["client"]

    monkeypatch.setattr(openai, "AsyncOpenAI", fake_openai)
    return captured, holder


async def test_openai_gateway_passes_model_and_client_args(monkeypatch):
    seen = {}
    captured, _ = _install_fake_openai(monkeypatch, response=_response("ok"), seen=seen)

    cfg = _config(provider="glm", base_url="https://glm.example/v4", model="glm-4.6")
    result = await OpenAICompatibleGateway().chat([{"role": "user", "content": "hi"}], None, cfg)

    assert result.content == "ok"
    assert captured == {"api_key": cfg.api_key, "base_url": cfg.base_url}
    assert seen["model"] == "glm-4.6"
    assert seen["temperature"] == 0.3


async def test_openai_gateway_effort_respects_supports_effort(monkeypatch):
    seen = {}
    _install_fake_openai(monkeypatch, response=_response("ok"), seen=seen)

    await OpenAICompatibleGateway().chat(
        [], None, _config(reasoning_effort="high", supports_effort=True)
    )
    assert seen["reasoning_effort"] == "high"

    seen.clear()
    _install_fake_openai(monkeypatch, response=_response("ok"), seen=seen)
    await OpenAICompatibleGateway().chat(
        [], None, _config(reasoning_effort="high", supports_effort=False)
    )
    assert "reasoning_effort" not in seen


async def test_openai_gateway_passes_tools_and_parses_calls(monkeypatch):
    seen = {}
    _install_fake_openai(
        monkeypatch,
        response=_response(
            content="",
            tool_calls=[_tool_call("call_9", "get_resume", '{"id": "r1"}')],
        ),
        seen=seen,
    )
    tools = [{"type": "function", "function": {"name": "get_resume"}}]

    result = await OpenAICompatibleGateway().chat([], tools, _config())
    assert seen["tools"] == tools
    assert seen["tool_choice"] == "auto"
    assert result.tool_calls == [{"name": "get_resume", "arguments": {"id": "r1"}, "id": "call_9"}]


async def test_openai_gateway_invalid_arguments_raises_api_error(monkeypatch):
    _install_fake_openai(
        monkeypatch,
        response=_response(tool_calls=[_tool_call("call_9", "add", "[bad")]),
    )
    with pytest.raises(LLMGatewayError) as info:
        await OpenAICompatibleGateway().chat([], None, _config())
    assert info.value.kind == "api"


async def test_openai_gateway_reports_usage_and_latency(monkeypatch):
    _install_fake_openai(monkeypatch, response=_response("ok", usage=_usage()))

    result = await OpenAICompatibleGateway().chat([], None, _config())
    assert result.usage == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
    }
    assert result.cost is None
    assert result.latency_ms is not None and result.latency_ms >= 0


@pytest.mark.parametrize(
    "exc, expected_kind",
    [
        (
            openai.AuthenticationError("bad key", response=_fake_httpx_response(401), body=None),
            "auth",
        ),
        (
            openai.PermissionDeniedError(
                "forbidden", response=_fake_httpx_response(403), body=None
            ),
            "auth",
        ),
        (openai.APIConnectionError(request=_fake_httpx_request()), "network"),
        (httpx2.ConnectError("refused"), "network"),
        (OSError("socket down"), "network"),
        (
            openai.RateLimitError("limited", response=_fake_httpx_response(429), body=None),
            "api",
        ),
    ],
)
async def test_openai_gateway_error_classification(monkeypatch, exc, expected_kind):
    _install_fake_openai(monkeypatch, error=exc)

    with pytest.raises(LLMGatewayError) as info:
        await OpenAICompatibleGateway().chat([], None, _config())
    assert info.value.kind == expected_kind


async def test_openai_gateway_error_message_does_not_leak_api_key(monkeypatch):
    key = "sk-another-secret"
    _install_fake_openai(
        monkeypatch,
        error=openai.AuthenticationError(
            f"bad credential {key}", response=_fake_httpx_response(401), body=None
        ),
    )

    with pytest.raises(LLMGatewayError) as info:
        await OpenAICompatibleGateway().chat([], None, _config(api_key=key))
    assert key not in str(info.value)
    assert "***" in str(info.value)


async def test_both_gateways_share_response_shape(monkeypatch):
    """两个实现返回同一 LLMResponse 类型，便于运行时无感切换。"""
    monkeypatch.setattr(litellm, "acompletion", _const(_response("a", usage=_usage())))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)
    _install_fake_openai(monkeypatch, response=_response("b", usage=_usage()))

    litellm_result = await LitellmGateway().chat([], None, _config())
    openai_result = await OpenAICompatibleGateway().chat([], None, _config())
    assert isinstance(litellm_result, LLMResponse)
    assert isinstance(openai_result, LLMResponse)
    assert litellm_result.usage == openai_result.usage


# ---------------------------------------------------------------------------
# 流式：测试替身
# ---------------------------------------------------------------------------


def _text_chunk(text):
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(delta=types.SimpleNamespace(content=text, tool_calls=None))],
        usage=None,
    )


def _tool_chunk(index, *, call_id=None, name=None, arguments=None):
    function = types.SimpleNamespace(name=name, arguments=arguments)
    delta = types.SimpleNamespace(
        content=None,
        tool_calls=[types.SimpleNamespace(index=index, id=call_id, function=function)],
    )
    return types.SimpleNamespace(choices=[types.SimpleNamespace(delta=delta)], usage=None)


def _usage_chunk(usage):
    return types.SimpleNamespace(choices=[], usage=usage)


def _stream_factory(chunks, error=None):
    """返回一个可重复调用的工厂，每次调用产出新的异步 chunk 迭代器。"""

    def build():
        async def iterator():
            for chunk in chunks:
                yield chunk
            if error is not None:
                raise error

        return iterator()

    return build


def _install_litellm_stream(monkeypatch, results, calls=None):
    """results 元素为异常或 chunk 工厂；依次在 acompletion 调用中消费。"""
    calls = [] if calls is None else calls

    async def fake(**kwargs):
        calls.append(kwargs)
        result = results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result()

    monkeypatch.setattr(litellm, "acompletion", fake)
    return calls


class _StreamClient:
    """openai.AsyncOpenAI 替身：create 返回异步 chunk 迭代器或抛异常。"""

    def __init__(self, results, calls):
        self._results = list(results)
        self.calls = calls
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        result = self._results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result()


def _install_fake_openai_stream(monkeypatch, results, calls=None):
    calls = [] if calls is None else calls

    def fake_openai(**kwargs):
        return _StreamClient(results, calls)

    monkeypatch.setattr(openai, "AsyncOpenAI", fake_openai)
    return calls


async def _collect(iterator):
    return [event async for event in iterator]


# ---------------------------------------------------------------------------
# FakeGateway：流式
# ---------------------------------------------------------------------------


async def test_fake_gateway_streams_text_chunks_then_final_response():
    response = LLMResponse(
        content="abcdefghij",
        tool_calls=[{"name": "add", "arguments": {"a": 1}, "id": "c1"}],
        usage={"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
        cost=0.01,
        latency_ms=12.0,
    )
    gateway = FakeGateway([response])

    events = await _collect(
        gateway.stream_chat([{"role": "user", "content": "hi"}], None, _config())
    )

    assert [event.text for event in events[:-1]] == ["abcd", "efgh", "ij"]
    assert all(event.response is None for event in events[:-1])
    assert events[-1].text == ""
    assert events[-1].response is response
    assert gateway.script == []
    assert gateway.stream_seen[0]["messages"] == [{"role": "user", "content": "hi"}]


async def test_fake_gateway_stream_chunk_size_is_configurable():
    gateway = FakeGateway([LLMResponse(content="abcdef")], chunk_size=2)
    events = await _collect(gateway.stream_chat([], None, _config()))
    assert [event.text for event in events[:-1]] == ["ab", "cd", "ef"]


async def test_fake_gateway_chat_still_works_and_does_not_touch_stream_seen():
    gateway = FakeGateway([("hello", [])])
    result = await gateway.chat([], None, _config())
    assert result.content == "hello"
    assert len(gateway.seen) == 1
    assert gateway.stream_seen == []


async def test_fake_gateway_emits_only_final_event_for_empty_content():
    response = LLMResponse(content="", tool_calls=[{"name": "x", "arguments": {}, "id": "1"}])
    events = await _collect(FakeGateway([response]).stream_chat([], None, _config()))
    assert len(events) == 1
    assert events[0].text == ""
    assert events[0].response is response


# ---------------------------------------------------------------------------
# LitellmGateway：流式
# ---------------------------------------------------------------------------


async def test_litellm_stream_yields_text_and_final_response(monkeypatch):
    calls = _install_litellm_stream(
        monkeypatch,
        [_stream_factory([_text_chunk("你好"), _text_chunk("，世界"), _usage_chunk(_usage())])],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda **kwargs: 0.02)

    events = await _collect(
        LitellmGateway().stream_chat([{"role": "user", "content": "hi"}], None, _config())
    )

    assert [event.text for event in events[:-1]] == ["你好", "，世界"]
    response = events[-1].response
    assert response is not None
    assert response.content == "你好，世界"
    assert response.tool_calls == []
    assert response.usage == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
    }
    assert response.cost == 0.02
    assert response.latency_ms is not None and response.latency_ms >= 0
    assert calls[0]["stream"] is True
    assert calls[0]["stream_options"] == {"include_usage": True}


async def test_litellm_stream_aggregates_tool_call_chunks(monkeypatch):
    _install_litellm_stream(
        monkeypatch,
        [
            _stream_factory(
                [
                    _tool_chunk(0, call_id="call_1", name="create_resume", arguments='{"title":'),
                    _tool_chunk(1, call_id="call_2", name="list_resumes", arguments="{}"),
                    _tool_chunk(0, arguments=' "x"}'),
                    _usage_chunk(_usage()),
                ]
            )
        ],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda **kwargs: 0.0)

    events = await _collect(LitellmGateway().stream_chat([], None, _config()))
    response = events[-1].response

    assert [event.text for event in events[:-1]] == []
    assert response.content == ""
    assert response.tool_calls == [
        {"name": "create_resume", "arguments": {"title": "x"}, "id": "call_1"},
        {"name": "list_resumes", "arguments": {}, "id": "call_2"},
    ]


@pytest.mark.parametrize("raw", ["{not json}", "[1, 2]"])
async def test_litellm_stream_invalid_tool_arguments_raises_api_error(monkeypatch, raw):
    _install_litellm_stream(
        monkeypatch,
        [
            _stream_factory(
                [
                    _tool_chunk(0, call_id="call_1", name="add", arguments=raw),
                    _usage_chunk(_usage()),
                ]
            )
        ],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda **kwargs: 0.0)

    with pytest.raises(LLMGatewayError) as info:
        await _collect(LitellmGateway().stream_chat([], None, _config()))
    assert info.value.kind == "api"
    assert "tool_calls" in str(info.value)


async def test_litellm_stream_without_usage_still_records_latency(monkeypatch):
    calls = _install_litellm_stream(monkeypatch, [_stream_factory([_text_chunk("hi")])])
    monkeypatch.setattr(litellm, "completion_cost", lambda **kwargs: 0.0)

    events = await _collect(LitellmGateway().stream_chat([], None, _config()))
    response = events[-1].response

    assert response.content == "hi"
    assert response.usage is None
    assert response.cost is None
    assert response.latency_ms is not None and response.latency_ms >= 0
    assert len(calls) == 1


async def test_litellm_stream_retries_without_stream_options_on_api_error(monkeypatch):
    calls = _install_litellm_stream(
        monkeypatch,
        [
            ValueError("stream_options not supported"),
            _stream_factory([_text_chunk("ok"), _usage_chunk(_usage())]),
        ],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda **kwargs: 0.0)

    events = await _collect(LitellmGateway().stream_chat([], None, _config()))

    assert [event.text for event in events[:-1]] == ["ok"]
    assert calls[0]["stream"] is True
    assert calls[0]["stream_options"] == {"include_usage": True}
    assert calls[1]["stream"] is True
    assert "stream_options" not in calls[1]


async def test_litellm_stream_auth_error_does_not_retry_and_redacts_key(monkeypatch):
    key = "sk-stream-secret"
    calls = _install_litellm_stream(
        monkeypatch,
        [litellm.AuthenticationError(f"bad credential {key}", "deepseek", "deepseek-chat")],
    )

    with pytest.raises(LLMGatewayError) as info:
        await _collect(LitellmGateway().stream_chat([], None, _config(api_key=key)))
    assert info.value.kind == "auth"
    assert key not in str(info.value)
    assert "***" in str(info.value)
    assert len(calls) == 1


async def test_litellm_stream_midstream_error_is_classified(monkeypatch):
    _install_litellm_stream(
        monkeypatch,
        [
            _stream_factory(
                [_text_chunk("partial")],
                error=litellm.APIConnectionError("down", "openai", "glm-4.6"),
            )
        ],
    )
    received = []
    with pytest.raises(LLMGatewayError) as info:
        async for event in LitellmGateway().stream_chat([], None, _config()):
            received.append(event)

    assert info.value.kind == "network"
    assert [event.text for event in received] == ["partial"]


# ---------------------------------------------------------------------------
# OpenAICompatibleGateway：流式
# ---------------------------------------------------------------------------


async def test_openai_gateway_stream_yields_text_and_final_response(monkeypatch):
    calls = _install_fake_openai_stream(
        monkeypatch,
        [_stream_factory([_text_chunk("hello"), _usage_chunk(_usage())])],
    )
    cfg = _config(provider="glm", base_url="https://glm.example/v4", model="glm-4.6")

    events = await _collect(
        OpenAICompatibleGateway().stream_chat([{"role": "user", "content": "hi"}], None, cfg)
    )

    assert [event.text for event in events[:-1]] == ["hello"]
    response = events[-1].response
    assert response.content == "hello"
    assert response.usage == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
    }
    assert response.cost is None
    assert response.latency_ms is not None and response.latency_ms >= 0
    assert calls[0]["model"] == "glm-4.6"
    assert calls[0]["stream"] is True
    assert calls[0]["stream_options"] == {"include_usage": True}


async def test_openai_gateway_stream_aggregates_tool_call_chunks(monkeypatch):
    _install_fake_openai_stream(
        monkeypatch,
        [
            _stream_factory(
                [
                    _tool_chunk(0, call_id="call_1", name="get_resume", arguments='{"id":'),
                    _tool_chunk(0, arguments=' "r1"}'),
                    _usage_chunk(_usage()),
                ]
            )
        ],
    )
    events = await _collect(OpenAICompatibleGateway().stream_chat([], None, _config()))
    response = events[-1].response

    assert response.tool_calls == [
        {"name": "get_resume", "arguments": {"id": "r1"}, "id": "call_1"}
    ]


async def test_openai_gateway_stream_invalid_arguments_raises_api_error(monkeypatch):
    _install_fake_openai_stream(
        monkeypatch,
        [_stream_factory([_tool_chunk(0, call_id="call_1", name="add", arguments="[bad")])],
    )
    with pytest.raises(LLMGatewayError) as info:
        await _collect(OpenAICompatibleGateway().stream_chat([], None, _config()))
    assert info.value.kind == "api"


async def test_openai_gateway_stream_without_usage_still_records_latency(monkeypatch):
    _install_fake_openai_stream(monkeypatch, [_stream_factory([_text_chunk("hi")])])

    events = await _collect(OpenAICompatibleGateway().stream_chat([], None, _config()))
    response = events[-1].response

    assert response.content == "hi"
    assert response.usage is None
    assert response.latency_ms is not None and response.latency_ms >= 0


async def test_openai_gateway_stream_retries_without_stream_options(monkeypatch):
    calls = _install_fake_openai_stream(
        monkeypatch,
        [
            openai.BadRequestError(
                "stream_options unsupported",
                response=_fake_httpx_response(400),
                body=None,
            ),
            _stream_factory([_text_chunk("ok")]),
        ],
    )

    events = await _collect(OpenAICompatibleGateway().stream_chat([], None, _config()))

    assert [event.text for event in events[:-1]] == ["ok"]
    assert calls[0]["stream_options"] == {"include_usage": True}
    assert calls[1]["stream"] is True
    assert "stream_options" not in calls[1]


@pytest.mark.parametrize(
    "exc, expected_kind",
    [
        (
            openai.AuthenticationError("bad key", response=_fake_httpx_response(401), body=None),
            "auth",
        ),
        (openai.APIConnectionError(request=_fake_httpx_request()), "network"),
        (httpx2.ConnectError("refused"), "network"),
        (OSError("socket down"), "network"),
        (
            openai.RateLimitError("limited", response=_fake_httpx_response(429), body=None),
            "api",
        ),
    ],
)
async def test_openai_gateway_stream_error_classification(monkeypatch, exc, expected_kind):
    calls = _install_fake_openai_stream(monkeypatch, [exc])

    with pytest.raises(LLMGatewayError) as info:
        await _collect(OpenAICompatibleGateway().stream_chat([], None, _config()))
    assert info.value.kind == expected_kind
    # API 类错误会在产出前去掉 stream_options 重试一次；auth/network 不重试。
    assert len(calls) == (2 if expected_kind == "api" else 1)


async def test_openai_gateway_stream_error_message_does_not_leak_api_key(monkeypatch):
    key = "sk-openai-stream-secret"
    _install_fake_openai_stream(
        monkeypatch,
        [
            openai.AuthenticationError(
                f"bad credential {key}", response=_fake_httpx_response(401), body=None
            )
        ],
    )

    with pytest.raises(LLMGatewayError) as info:
        await _collect(OpenAICompatibleGateway().stream_chat([], None, _config(api_key=key)))
    assert key not in str(info.value)
    assert "***" in str(info.value)


async def test_openai_gateway_stream_midstream_error_is_classified(monkeypatch):
    _install_fake_openai_stream(
        monkeypatch,
        [
            _stream_factory(
                [_text_chunk("partial")],
                error=openai.APIConnectionError(request=_fake_httpx_request()),
            )
        ],
    )
    received = []
    with pytest.raises(LLMGatewayError) as info:
        async for event in OpenAICompatibleGateway().stream_chat([], None, _config()):
            received.append(event)

    assert info.value.kind == "network"
    assert [event.text for event in received] == ["partial"]


# ---------------------------------------------------------------------------
# 思考内容：字段提取与同步响应
# ---------------------------------------------------------------------------


def _reasoning_chunk(reasoning, content=None):
    """构造一个带思考增量的流式 chunk；content 非空时同时携带正文。"""
    delta = types.SimpleNamespace(content=content, reasoning_content=reasoning, tool_calls=None)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(delta=delta)], usage=None)


def test_extract_reasoning_supports_field_names_and_shapes():
    """helper 兼容 reasoning_content/reasoning/thinking 与 dict/model_extra。"""
    from agent_runtime.framework.llm import _extract_reasoning

    assert _extract_reasoning({"reasoning_content": "a"}) == "a"
    assert _extract_reasoning({"reasoning": "b"}) == "b"
    assert _extract_reasoning({"thinking": "c"}) == "c"
    assert _extract_reasoning({"model_extra": {"reasoning_content": "d"}}) == "d"
    assert _extract_reasoning({"model_extra": {"reasoning": "e"}}) == "e"

    obj = types.SimpleNamespace(reasoning_content="f")
    assert _extract_reasoning(obj) == "f"
    model_extra_obj = types.SimpleNamespace(model_extra={"thinking": "g"})
    assert _extract_reasoning(model_extra_obj) == "g"


def test_extract_reasoning_ignores_missing_and_non_string_values():
    """缺失、None 与非字符串思考字段一律按空串处理，不报错也不伪造。"""
    from agent_runtime.framework.llm import _extract_reasoning

    assert _extract_reasoning(None) == ""
    assert _extract_reasoning({}) == ""
    assert _extract_reasoning({"reasoning_content": None}) == ""
    assert _extract_reasoning({"reasoning_content": 123}) == ""
    assert _extract_reasoning({"reasoning": ["not", "text"]}) == ""
    assert _extract_reasoning(types.SimpleNamespace(content="正文")) == ""


@pytest.mark.parametrize("field", ["reasoning_content", "reasoning"])
async def test_litellm_chat_extracts_reasoning_separately(monkeypatch, field):
    """非流式响应中的思考字段进入 reasoning，正文仍保持独立。"""
    response = _response("正文")
    setattr(response.choices[0].message, field, "思考内容")
    monkeypatch.setattr(litellm, "acompletion", _const(response))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = await LitellmGateway().chat([], None, _config())

    assert result.reasoning == "思考内容"
    assert result.content == "正文"
    assert "思考内容" not in result.content


@pytest.mark.parametrize("field", ["reasoning_content", "reasoning", "thinking"])
async def test_litellm_chat_extracts_reasoning_from_model_extra(monkeypatch, field):
    """litellm 把未知思考字段放进 model_extra 时也能读取。"""
    response = _response("正文")
    response.choices[0].message.model_extra = {field: "思考内容"}
    monkeypatch.setattr(litellm, "acompletion", _const(response))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = await LitellmGateway().chat([], None, _config())

    assert result.reasoning == "思考内容"
    assert result.content == "正文"


async def test_litellm_chat_without_reasoning_keeps_empty_string(monkeypatch):
    """未返回思考字段时 reasoning 为空串，正文与工具解析不受影响。"""
    monkeypatch.setattr(
        litellm,
        "acompletion",
        _const(_response("ok", tool_calls=[_tool_call("c1", "add", "{}")])),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = await LitellmGateway().chat([], None, _config())

    assert result.reasoning == ""
    assert result.content == "ok"
    assert result.tool_calls == [{"name": "add", "arguments": {}, "id": "c1"}]


async def test_openai_gateway_chat_extracts_reasoning(monkeypatch):
    """OpenAI 兼容兜底网关使用同一套思考字段提取逻辑。"""
    response = _response("正文")
    response.choices[0].message.reasoning_content = "思考内容"
    _install_fake_openai(monkeypatch, response=response)

    result = await OpenAICompatibleGateway().chat([], None, _config())

    assert result.reasoning == "思考内容"
    assert result.content == "正文"


# ---------------------------------------------------------------------------
# 思考内容：流式事件
# ---------------------------------------------------------------------------


async def test_litellm_stream_yields_reasoning_before_text_and_full_final(monkeypatch):
    """思考事件先于正文，结束响应携带完整思考与正文。"""
    _install_litellm_stream(
        monkeypatch,
        [
            _stream_factory(
                [
                    _reasoning_chunk("思考"),
                    _reasoning_chunk("过程"),
                    _text_chunk("正文"),
                    _usage_chunk(_usage()),
                ]
            )
        ],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda **kwargs: 0.0)

    events = await _collect(LitellmGateway().stream_chat([], None, _config()))

    assert [(event.reasoning, event.text) for event in events[:-1]] == [
        ("思考", ""),
        ("过程", ""),
        ("", "正文"),
    ]
    response = events[-1].response
    assert response.reasoning == "思考过程"
    assert response.content == "正文"


async def test_litellm_stream_separates_reasoning_and_text_in_same_delta(monkeypatch):
    """同一分片同时带思考与正文时，二者分别进入 reasoning 与 text。"""
    _install_litellm_stream(
        monkeypatch,
        [_stream_factory([_reasoning_chunk("思考", content="正文")])],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda **kwargs: 0.0)

    events = await _collect(LitellmGateway().stream_chat([], None, _config()))

    assert [(event.reasoning, event.text) for event in events[:-1]] == [
        ("思考", ""),
        ("", "正文"),
    ]
    assert events[-1].response.reasoning == "思考"
    assert events[-1].response.content == "正文"


async def test_litellm_stream_without_reasoning_stays_empty(monkeypatch):
    """没有思考字段时所有事件的 reasoning 为空，原有文本流行为不变。"""
    _install_litellm_stream(monkeypatch, [_stream_factory([_text_chunk("你好")])])
    monkeypatch.setattr(litellm, "completion_cost", lambda **kwargs: 0.0)

    events = await _collect(LitellmGateway().stream_chat([], None, _config()))

    assert [event.text for event in events[:-1]] == ["你好"]
    assert all(event.reasoning == "" for event in events)
    assert events[-1].response.reasoning == ""


async def test_fake_gateway_streams_reasoning_chunks_before_text():
    """FakeGateway 先切分思考，再切分正文，结束响应保留完整思考。"""
    response = LLMResponse(content="正文", reasoning="思考内容")
    events = await _collect(FakeGateway([response], chunk_size=2).stream_chat([], None, _config()))

    assert [(event.reasoning, event.text) for event in events[:-1]] == [
        ("思考", ""),
        ("内容", ""),
        ("", "正文"),
    ]
    assert events[-1].response is response
    assert events[-1].response.reasoning == "思考内容"


async def test_fake_gateway_add_accepts_reasoning():
    """add() 支持思考参数，且不破坏既有 (content, tool_calls) 脚本。"""
    plain = await FakeGateway([("hello", [])]).chat([], None, _config())
    scripted = await FakeGateway().add("正文", reasoning="思考").chat([], None, _config())
    events = await _collect(
        FakeGateway().add("正文", reasoning="思考").stream_chat([], None, _config())
    )

    assert plain.content == "hello"
    assert plain.reasoning == ""
    assert scripted.reasoning == "思考"
    assert events[-1].response.reasoning == "思考"


# ---------------------------------------------------------------------------
# 思考内容：LLMGatewayChatModel 适配器
# ---------------------------------------------------------------------------


async def test_chat_model_reasoning_sink_incremental_and_final_metadata():
    """astream 把思考增量交给 sink，不混入正文；结束 chunk 带完整思考。"""
    from agent_runtime.framework.llm_adapter import build_llm_gateway_model
    from langchain_core.messages import HumanMessage

    received: list[str] = []

    async def sink(text):
        received.append(text)

    response = LLMResponse(content="正文", reasoning="思考过程")
    model = build_llm_gateway_model(
        FakeGateway([response], chunk_size=2),
        _config(),
        reasoning_sink=sink,
    )

    chunks = [chunk async for chunk in model.astream([HumanMessage(content="hi")])]

    assert received == ["思考", "过程"]
    assert "".join(chunk.content for chunk in chunks) == "正文"
    final = next(
        chunk for chunk in reversed(chunks) if chunk.additional_kwargs.get("reasoning_content")
    )
    assert final.content == ""
    assert final.additional_kwargs["reasoning_content"] == "思考过程"
    assert final.response_metadata["gateway_reasoning"] == "思考过程"


async def test_chat_model_supports_sync_reasoning_sink():
    """reasoning_sink 返回普通值时直接调用，无需 await。"""
    from agent_runtime.framework.llm_adapter import build_llm_gateway_model
    from langchain_core.messages import HumanMessage

    received: list[str] = []
    model = build_llm_gateway_model(
        FakeGateway([LLMResponse(content="正文", reasoning="思考")]),
        _config(),
        reasoning_sink=received.append,
    )

    _ = [chunk async for chunk in model.astream([HumanMessage(content="hi")])]

    assert received == ["思考"]


async def test_chat_model_ainvoke_exposes_reasoning_metadata():
    """同步调用路径把完整思考写入 additional_kwargs 与 response_metadata。"""
    from agent_runtime.framework.llm_adapter import build_llm_gateway_model
    from langchain_core.messages import HumanMessage

    model = build_llm_gateway_model(
        FakeGateway([LLMResponse(content="正文", reasoning="思考内容")]),
        _config(),
    )

    message = await model.ainvoke([HumanMessage(content="hi")])

    assert message.content == "正文"
    assert message.additional_kwargs["reasoning_content"] == "思考内容"
    assert message.response_metadata["gateway_reasoning"] == "思考内容"


async def test_chat_model_without_reasoning_has_no_reasoning_metadata():
    """无思考内容时不写入空元数据，流式 sink 也不会被调用。"""
    from agent_runtime.framework.llm_adapter import build_llm_gateway_model
    from langchain_core.messages import HumanMessage

    received: list[str] = []

    async def sink(text):
        received.append(text)

    model = build_llm_gateway_model(
        FakeGateway([("hello", []), ("hello", [])]),
        _config(),
        reasoning_sink=sink,
    )

    message = await model.ainvoke([HumanMessage(content="hi")])
    chunks = [chunk async for chunk in model.astream([HumanMessage(content="hi")])]

    assert received == []
    assert "reasoning_content" not in message.additional_kwargs
    assert "gateway_reasoning" not in message.response_metadata
    assert all("reasoning_content" not in chunk.additional_kwargs for chunk in chunks)
