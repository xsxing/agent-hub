"""DeepSeek 客户端封装的单元测试（全程 mock，不发真实请求）。"""

import httpx2
import openai
import pytest
from agent_runtime.deepseek import DeepseekClient, DeepseekError


class _Function:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _ToolCall:
    def __init__(self, id, name, arguments):
        self.id = id
        self.function = _Function(name, arguments)


class _Message:
    def __init__(self, content, tool_calls):
        self.content = content
        self.tool_calls = tool_calls or None


class _Choice:
    def __init__(self, message):
        self.message = message


class _Response:
    def __init__(self, message):
        self.choices = [_Choice(message)]


def _fake_request():
    return httpx2.Request("POST", "https://api.deepseek.com/chat/completions")


async def test_chat_without_api_key_raises(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        DeepseekClient()


async def test_chat_parses_tool_calls(monkeypatch):
    client = DeepseekClient(api_key="fake")

    async def fake_create(**kwargs):
        assert kwargs["model"] == "deepseek-chat"
        assert kwargs["temperature"] == 0.3
        return _Response(
            _Message(
                content="",
                tool_calls=[_ToolCall("call_1", "create_resume", '{"title": "x"}')],
            )
        )

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    content, tool_calls = await client.chat([{"role": "user", "content": "hi"}])
    assert content == ""
    assert tool_calls == [{"name": "create_resume", "arguments": {"title": "x"}, "id": "call_1"}]


async def test_chat_passes_tools_and_temperature(monkeypatch):
    client = DeepseekClient(api_key="fake")
    seen = {}

    async def fake_create(**kwargs):
        seen.update(kwargs)
        return _Response(_Message(content="好的", tool_calls=None))

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    tools = [{"type": "function", "function": {"name": "add"}}]
    content, tool_calls = await client.chat(
        [{"role": "user", "content": "1+1"}], tools=tools, temperature=0.7
    )
    assert content == "好的"
    assert tool_calls == []
    assert seen["tools"] == tools
    assert seen["temperature"] == 0.7


async def test_chat_returns_content_and_tool_calls_together(monkeypatch):
    """content 与 tool_calls 同时非空时原样返回两者。"""
    client = DeepseekClient(api_key="fake")

    async def fake_create(**_):
        return _Response(
            _Message(
                content="我先查一下",
                tool_calls=[_ToolCall("call_2", "list_orders", "[]")],
            )
        )

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    content, tool_calls = await client.chat([{"role": "user", "content": "看下订单"}])
    assert content == "我先查一下"
    assert tool_calls == [{"name": "list_orders", "arguments": [], "id": "call_2"}]


async def test_invalid_arguments_json_raises_api_error(monkeypatch):
    client = DeepseekClient(api_key="fake")

    async def fake_create(**_):
        return _Response(
            _Message(
                content="",
                tool_calls=[_ToolCall("call_3", "add", "{not json}")],
            )
        )

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    with pytest.raises(DeepseekError) as info:
        await client.chat([{"role": "user", "content": "hi"}])
    assert info.value.kind == "api"


async def test_empty_choices_raises_api_error(monkeypatch):
    """200 但 choices 为空时按 API 层错误处理，不抛裸 IndexError。"""
    client = DeepseekClient(api_key="fake")

    response = _Response(_Message(content="", tool_calls=None))
    response.choices = []

    async def fake_create(**_):
        return response

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    with pytest.raises(DeepseekError) as info:
        await client.chat([{"role": "user", "content": "hi"}])
    assert info.value.kind == "api"


@pytest.mark.parametrize("exc_kind", ["auth", "network", "httpx", "api"])
async def test_exceptions_are_classified(monkeypatch, exc_kind):
    client = DeepseekClient(api_key="fake")

    async def fake_create(**kwargs):
        if exc_kind == "auth":
            raise openai.AuthenticationError("bad key", response=_fake_response(401), body={})
        if exc_kind == "network":
            raise openai.APIConnectionError(request=_fake_request())
        if exc_kind == "httpx":
            raise httpx2.ConnectError("refused")  # SDK 未包装就抛出的底层网络错误
        raise openai.RateLimitError("limited", response=_fake_response(429), body={})

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    with pytest.raises(DeepseekError) as info:
        await client.chat([{"role": "user", "content": "hi"}])
    assert (
        info.value.kind
        == {"auth": "auth", "network": "network", "httpx": "network", "api": "api"}[exc_kind]
    )


def _fake_request():
    return httpx2.Request("POST", "https://api.deepseek.com/chat/completions")


def _fake_response(status):
    return httpx2.Response(status, request=_fake_request())
