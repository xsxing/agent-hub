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
    LLMConfig,
    LLMGatewayError,
    LLMResponse,
    LitellmGateway,
    OpenAICompatibleGateway,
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
def test_litellm_provider_mapping(
    monkeypatch, provider, base_url, model, expected_model, expect_api_base
):
    """三种 provider 的模型前缀与 api_base 映射符合约定。"""
    seen = {}

    def fake_completion(**kwargs):
        seen.update(kwargs)
        return _response("ok")

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.01)

    cfg = _config(provider, base_url=base_url, model=model)
    result = LitellmGateway().chat([{"role": "user", "content": "hi"}], None, cfg)

    assert result.content == "ok"
    assert seen["model"] == expected_model
    assert seen["api_key"] == cfg.api_key
    assert seen["temperature"] == 0.3
    if expect_api_base:
        assert seen["api_base"] == base_url
    else:
        assert "api_base" not in seen


def test_litellm_model_already_prefixed_is_not_doubled(monkeypatch):
    """模型名已带相同前缀时不再重复拼接（防御性行为）。"""
    seen = {}
    monkeypatch.setattr(
        litellm,
        "completion",
        lambda **kwargs: (seen.update(kwargs), _response("ok"))[1],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    cfg = _config(provider="glm", base_url="https://glm.example/v4", model="openai/glm-4.6")
    LitellmGateway().chat([], None, cfg)
    assert seen["model"] == "openai/glm-4.6"


# ---------------------------------------------------------------------------
# LitellmGateway：思考等级与工具参数
# ---------------------------------------------------------------------------


def test_litellm_sends_effort_when_supported(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        litellm,
        "completion",
        lambda **kwargs: (seen.update(kwargs), _response("ok"))[1],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    cfg = _config(reasoning_effort="high", supports_effort=True)
    LitellmGateway().chat([], None, cfg)
    assert seen["reasoning_effort"] == "high"


@pytest.mark.parametrize(
    "effort, supports_effort",
    [
        ("high", False),   # GLM 等不支持思考等级的供应商
        (None, True),       # 未配置
        ("medium", True),   # 不在合法集合内
    ],
)
def test_litellm_omits_effort_when_not_applicable(monkeypatch, effort, supports_effort):
    seen = {}
    monkeypatch.setattr(
        litellm,
        "completion",
        lambda **kwargs: (seen.update(kwargs), _response("ok"))[1],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    cfg = _config(reasoning_effort=effort, supports_effort=supports_effort)
    LitellmGateway().chat([], None, cfg)
    assert "reasoning_effort" not in seen


def test_litellm_passes_tools_and_tool_choice(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        litellm,
        "completion",
        lambda **kwargs: (seen.update(kwargs), _response("ok"))[1],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    tools = [{"type": "function", "function": {"name": "add", "parameters": {}}}]
    LitellmGateway().chat([], tools, _config())
    assert seen["tools"] == tools
    assert seen["tool_choice"] == "auto"


def test_litellm_omits_tools_when_empty(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        litellm,
        "completion",
        lambda **kwargs: (seen.update(kwargs), _response("ok"))[1],
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    LitellmGateway().chat([], [], _config())
    assert "tools" not in seen
    assert "tool_choice" not in seen


# ---------------------------------------------------------------------------
# LitellmGateway：响应解析
# ---------------------------------------------------------------------------


def test_litellm_parses_tool_calls(monkeypatch):
    monkeypatch.setattr(
        litellm,
        "completion",
        lambda **kwargs: _response(
            content="我先查一下",
            tool_calls=[_tool_call("call_1", "create_resume", '{"title": "x"}')],
        ),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = LitellmGateway().chat([], None, _config())
    assert result.content == "我先查一下"
    assert result.tool_calls == [
        {"name": "create_resume", "arguments": {"title": "x"}, "id": "call_1"}
    ]


def test_litellm_invalid_tool_arguments_raises_api_error(monkeypatch):
    monkeypatch.setattr(
        litellm,
        "completion",
        lambda **kwargs: _response(
            tool_calls=[_tool_call("call_2", "add", "{not json}")]
        ),
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    with pytest.raises(LLMGatewayError) as info:
        LitellmGateway().chat([], None, _config())
    assert info.value.kind == "api"
    assert "tool_calls" in str(info.value)


def test_litellm_empty_choices_raises_api_error(monkeypatch):
    response = _response("")
    response.choices = []
    monkeypatch.setattr(litellm, "completion", lambda **kwargs: response)
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    with pytest.raises(LLMGatewayError) as info:
        LitellmGateway().chat([], None, _config())
    assert info.value.kind == "api"


# ---------------------------------------------------------------------------
# LitellmGateway：用量 / 成本 / 耗时
# ---------------------------------------------------------------------------


def test_litellm_reports_usage_cost_and_latency(monkeypatch):
    monkeypatch.setattr(
        litellm, "completion", lambda **kwargs: _response("ok", usage=_usage())
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0123)

    result = LitellmGateway().chat([], None, _config())
    assert result.usage == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
    }
    assert result.cost == 0.0123
    assert result.latency_ms is not None and result.latency_ms >= 0


def test_litellm_cost_failure_is_none_but_usage_kept(monkeypatch):
    monkeypatch.setattr(
        litellm, "completion", lambda **kwargs: _response("ok", usage=_usage())
    )

    def boom(*args, **kwargs):
        raise ValueError("no pricing info")

    monkeypatch.setattr(litellm, "completion_cost", boom)

    result = LitellmGateway().chat([], None, _config())
    assert result.cost is None
    assert result.usage["total_tokens"] == 15


def test_litellm_missing_usage_is_none(monkeypatch):
    monkeypatch.setattr(litellm, "completion", lambda **kwargs: _response("ok"))
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)

    result = LitellmGateway().chat([], None, _config())
    assert result.usage is None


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
def test_litellm_error_classification(monkeypatch, exc, expected_kind):
    def raise_error(**kwargs):
        raise exc

    monkeypatch.setattr(litellm, "completion", raise_error)

    with pytest.raises(LLMGatewayError) as info:
        LitellmGateway().chat([], None, _config())
    assert info.value.kind == expected_kind


def test_litellm_error_message_does_not_leak_api_key(monkeypatch):
    key = "sk-super-secret-value"

    def raise_error(**kwargs):
        raise litellm.AuthenticationError(f"bad credential {key}", "deepseek", "deepseek-chat")

    monkeypatch.setattr(litellm, "completion", raise_error)

    with pytest.raises(LLMGatewayError) as info:
        LitellmGateway().chat([], None, _config(api_key=key))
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
        self.chat = types.SimpleNamespace(
            completions=types.SimpleNamespace(create=self._create)
        )

    def _create(self, **kwargs):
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

    monkeypatch.setattr(openai, "OpenAI", fake_openai)
    return captured, holder


def test_openai_gateway_passes_model_and_client_args(monkeypatch):
    seen = {}
    captured, _ = _install_fake_openai(monkeypatch, response=_response("ok"), seen=seen)

    cfg = _config(provider="glm", base_url="https://glm.example/v4", model="glm-4.6")
    result = OpenAICompatibleGateway().chat(
        [{"role": "user", "content": "hi"}], None, cfg
    )

    assert result.content == "ok"
    assert captured == {"api_key": cfg.api_key, "base_url": cfg.base_url}
    assert seen["model"] == "glm-4.6"
    assert seen["temperature"] == 0.3


def test_openai_gateway_effort_respects_supports_effort(monkeypatch):
    seen = {}
    _install_fake_openai(monkeypatch, response=_response("ok"), seen=seen)

    OpenAICompatibleGateway().chat(
        [], None, _config(reasoning_effort="high", supports_effort=True)
    )
    assert seen["reasoning_effort"] == "high"

    seen.clear()
    _install_fake_openai(monkeypatch, response=_response("ok"), seen=seen)
    OpenAICompatibleGateway().chat(
        [], None, _config(reasoning_effort="high", supports_effort=False)
    )
    assert "reasoning_effort" not in seen


def test_openai_gateway_passes_tools_and_parses_calls(monkeypatch):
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

    result = OpenAICompatibleGateway().chat([], tools, _config())
    assert seen["tools"] == tools
    assert seen["tool_choice"] == "auto"
    assert result.tool_calls == [
        {"name": "get_resume", "arguments": {"id": "r1"}, "id": "call_9"}
    ]


def test_openai_gateway_invalid_arguments_raises_api_error(monkeypatch):
    _install_fake_openai(
        monkeypatch,
        response=_response(tool_calls=[_tool_call("call_9", "add", "[bad")]),
    )
    with pytest.raises(LLMGatewayError) as info:
        OpenAICompatibleGateway().chat([], None, _config())
    assert info.value.kind == "api"


def test_openai_gateway_reports_usage_and_latency(monkeypatch):
    _install_fake_openai(monkeypatch, response=_response("ok", usage=_usage()))

    result = OpenAICompatibleGateway().chat([], None, _config())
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
            openai.AuthenticationError(
                "bad key", response=_fake_httpx_response(401), body=None
            ),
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
            openai.RateLimitError(
                "limited", response=_fake_httpx_response(429), body=None
            ),
            "api",
        ),
    ],
)
def test_openai_gateway_error_classification(monkeypatch, exc, expected_kind):
    _install_fake_openai(monkeypatch, error=exc)

    with pytest.raises(LLMGatewayError) as info:
        OpenAICompatibleGateway().chat([], None, _config())
    assert info.value.kind == expected_kind


def test_openai_gateway_error_message_does_not_leak_api_key(monkeypatch):
    key = "sk-another-secret"
    _install_fake_openai(
        monkeypatch,
        error=openai.AuthenticationError(
            f"bad credential {key}", response=_fake_httpx_response(401), body=None
        ),
    )

    with pytest.raises(LLMGatewayError) as info:
        OpenAICompatibleGateway().chat([], None, _config(api_key=key))
    assert key not in str(info.value)
    assert "***" in str(info.value)


def test_both_gateways_share_response_shape(monkeypatch):
    """两个实现返回同一 LLMResponse 类型，便于运行时无感切换。"""
    monkeypatch.setattr(
        litellm, "completion", lambda **kwargs: _response("a", usage=_usage())
    )
    monkeypatch.setattr(litellm, "completion_cost", lambda *a, **k: 0.0)
    _install_fake_openai(monkeypatch, response=_response("b", usage=_usage()))

    litellm_result = LitellmGateway().chat([], None, _config())
    openai_result = OpenAICompatibleGateway().chat([], None, _config())
    assert isinstance(litellm_result, LLMResponse)
    assert isinstance(openai_result, LLMResponse)
    assert litellm_result.usage == openai_result.usage
