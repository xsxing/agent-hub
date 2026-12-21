"""多模态消息与 response_format 在网关/适配器路径的测试。"""

import types

import litellm
from agent_runtime.framework.llm import (
    LitellmGateway,
    LLMConfig,
    OpenAICompatibleGateway,
)
from agent_runtime.framework.llm_adapter import (
    _openai_content,
    build_llm_gateway_model,
    to_openai_messages,
)
from langchain_core.messages import HumanMessage, SystemMessage

from tests.fakes import FakeGateway

PNG_DATA_URL = "data:image/png;base64,iVBORw0KGgo="


def _config(**overrides):
    base = dict(
        provider="deepseek",
        base_url="https://api.deepseek.com",
        api_key="sk-test",
        model="deepseek-chat",
    )
    base.update(overrides)
    return LLMConfig(**base)


def _response(content="ok"):
    message = types.SimpleNamespace(content=content, tool_calls=None)
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(message=message)],
        usage=None,
    )


def _multimodal_messages():
    return [
        {"role": "system", "content": "你在看图"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "图里是什么？"},
                {
                    "type": "image_url",
                    "image_url": {"url": PNG_DATA_URL, "detail": "high"},
                },
            ],
        },
    ]


def test_openai_content_keeps_plain_string_and_preserves_image_parts():
    assert _openai_content("hello") == "hello"
    assert _openai_content([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]) == "ab"
    parts = _openai_content(
        [
            {"type": "text", "text": "看图"},
            {"type": "image_url", "image_url": {"url": PNG_DATA_URL, "detail": "low"}},
        ]
    )
    assert parts == [
        {"type": "text", "text": "看图"},
        {"type": "image_url", "image_url": {"url": PNG_DATA_URL, "detail": "low"}},
    ]


def test_to_openai_messages_converts_human_multimodal_content():
    messages = [
        SystemMessage(content="sys"),
        HumanMessage(
            content=[
                {"type": "text", "text": "看图"},
                {"type": "image_url", "image_url": {"url": PNG_DATA_URL, "detail": "auto"}},
            ]
        ),
    ]
    converted = to_openai_messages(messages)
    assert converted[0] == {"role": "system", "content": "sys"}
    assert converted[1] == {
        "role": "user",
        "content": [
            {"type": "text", "text": "看图"},
            {"type": "image_url", "image_url": {"url": PNG_DATA_URL, "detail": "auto"}},
        ],
    }


def test_to_openai_messages_keeps_plain_user_content_string():
    converted = to_openai_messages([HumanMessage(content="你好")])
    assert converted == [{"role": "user", "content": "你好"}]


async def test_chat_model_passes_multimodal_messages_to_gateway():
    gateway = FakeGateway([("ok", [])])
    model = build_llm_gateway_model(gateway, _config())
    await model.ainvoke(
        [
            HumanMessage(
                content=[
                    {"type": "text", "text": "看图"},
                    {"type": "image_url", "image_url": {"url": PNG_DATA_URL}},
                ]
            )
        ]
    )
    assert gateway.seen[0]["messages"][0]["content"][1]["type"] == "image_url"


async def test_litellm_passes_multimodal_content_and_response_format(monkeypatch):
    seen = {}

    async def fake_completion(**kwargs):
        seen.update(kwargs)
        return _response("ok")

    monkeypatch.setattr(litellm, "acompletion", fake_completion)
    fmt = {
        "type": "json_schema",
        "json_schema": {"name": "structured_output", "schema": {"type": "object"}, "strict": False},
    }
    cfg = _config(response_format=fmt)
    await LitellmGateway().chat(_multimodal_messages(), None, cfg)

    assert seen["messages"][1]["content"][1] == {
        "type": "image_url",
        "image_url": {"url": PNG_DATA_URL, "detail": "high"},
    }
    assert seen["response_format"] == fmt


async def test_litellm_omits_response_format_when_unsupported(monkeypatch):
    seen = {}

    async def fake_completion(**kwargs):
        seen.update(kwargs)
        return _response("ok")

    monkeypatch.setattr(litellm, "acompletion", fake_completion)
    fmt = {"type": "json_schema", "json_schema": {"name": "x", "schema": {}, "strict": False}}
    await LitellmGateway().chat(
        [], None, _config(response_format=fmt, supports_response_format=False)
    )
    assert "response_format" not in seen


async def test_openai_gateway_passes_response_format_and_multimodal(monkeypatch):
    seen = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.chat = types.SimpleNamespace(
                completions=types.SimpleNamespace(create=self._create)
            )

        async def _create(self, **kwargs):
            seen.update(kwargs)
            return _response("ok")

    monkeypatch.setattr(
        "agent_runtime.framework.llm.openai.AsyncOpenAI", lambda **kwargs: FakeClient()
    )
    fmt = {
        "type": "json_schema",
        "json_schema": {"name": "structured_output", "schema": {"type": "object"}, "strict": False},
    }
    await OpenAICompatibleGateway().chat(
        _multimodal_messages(), None, _config(provider="glm", model="glm-4.6", response_format=fmt)
    )
    assert seen["messages"][1]["content"][1]["type"] == "image_url"
    assert seen["response_format"] == fmt


async def test_resilient_gateway_preserves_response_format_on_fallback():
    from agent_runtime.framework.llm import LLMResponse
    from agent_runtime.framework.resilience import ResilientGateway

    calls = []
    response = LLMResponse(content="ok", latency_ms=1.0)

    class Inner:
        async def chat(self, messages, tools, config):
            calls.append(config)
            if len(calls) == 1:
                from agent_runtime.framework.llm import LLMGatewayError

                raise LLMGatewayError("network", "boom")
            return response

    fmt = {
        "type": "json_schema",
        "json_schema": {"name": "structured_output", "schema": {"type": "object"}, "strict": False},
    }
    gateway = ResilientGateway(
        Inner(),
        timeout_s=1,
        max_attempts=1,
        fallback_enabled=True,
        sleep=lambda _: None,
    )
    result = await gateway.chat(
        [], None, _config(response_format=fmt, fallback_models=("backup-model",))
    )
    assert result.content == "ok"
    assert len(calls) == 2
    assert calls[0].response_format == fmt
    assert calls[1].model == "backup-model"
    assert calls[1].response_format == fmt
