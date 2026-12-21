"""结构化输出运行时：response_format、校验、纠正重试与失败语义。"""

import json

import pytest
from agent_runtime.framework.agent import run
from agent_runtime.framework.llm import LLMConfig, LLMGatewayError
from agent_runtime.framework.models import AgentSpec, ToolBinding, ToolSpec
from agent_runtime.framework.structured_output import (
    MAX_STRUCTURED_RETRIES,
    STRUCTURED_OUTPUT_INVALID_TEXT,
)
from agent_runtime.framework.tools import Observation, StaticToolSource, ToolContext

from tests.fakes import FakeGateway

CONFIG = LLMConfig(
    provider="deepseek",
    base_url="https://api.deepseek.com",
    api_key="sk-test",
    model="deepseek-chat",
)
CTX = ToolContext(
    token="tok",
    tool_bridge_url="http://client",
    user_id=1,
    session_id="s1",
    agent_name="test",
)

SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "age": {"type": "integer"},
    },
    "required": ["name"],
    "additionalProperties": False,
}


def _agent(schema=SCHEMA, retries=1, tools=()):
    return AgentSpec(
        name="test",
        title="测试",
        system_prompt="你是测试",
        tools=ToolBinding(sources=tuple(tools)),
        response_schema=schema,
        structured_retries=retries,
    )


def _messages():
    return [
        {"role": "system", "content": "你是测试"},
        {"role": "user", "content": "输出 JSON"},
    ]


def test_agent_spec_validates_schema_and_retries_limits():
    with pytest.raises(ValueError):
        AgentSpec(name="t", title="t", system_prompt="p", response_schema={"type": "bad"})
    with pytest.raises(ValueError):
        AgentSpec(
            name="t", title="t", system_prompt="p", structured_retries=MAX_STRUCTURED_RETRIES + 1
        )
    spec = AgentSpec(
        name="t", title="t", system_prompt="p", response_schema=SCHEMA, structured_retries=0
    )
    assert spec.response_schema == SCHEMA


async def test_runtime_returns_structured_output_and_sets_response_format():
    gateway = FakeGateway([(json.dumps({"name": "Alice", "age": 30}), [])])
    result = await run(_agent(), _messages(), gateway, CONFIG, CTX)

    assert result.stop_reason == "completed"
    assert result.structured_output == {"name": "Alice", "age": 30}
    assert "structured_output_error" not in result.diagnostics
    sent_config = gateway.seen[0]["config"]
    assert sent_config.response_format["type"] == "json_schema"
    assert sent_config.response_format["json_schema"]["schema"] == SCHEMA


async def test_runtime_omits_response_format_when_provider_unsupported():
    gateway = FakeGateway([(json.dumps({"name": "Alice"}), [])])
    config = LLMConfig(
        provider="deepseek",
        base_url="https://api.deepseek.com",
        api_key="sk-test",
        model="deepseek-chat",
        supports_response_format=False,
    )
    result = await run(_agent(), _messages(), gateway, config, CTX)
    assert result.structured_output == {"name": "Alice"}
    assert gateway.seen[0]["config"].response_format is None


async def test_runtime_retries_after_invalid_json_then_succeeds():
    gateway = FakeGateway(
        [
            ("这不是 JSON", []),
            (json.dumps({"name": "Alice"}), []),
        ]
    )
    result = await run(_agent(retries=1), _messages(), gateway, CONFIG, CTX)

    assert result.stop_reason == "completed"
    assert result.reply == json.dumps({"name": "Alice"})
    assert result.structured_output == {"name": "Alice"}
    assert len(gateway.seen) == 2
    correction_messages = gateway.seen[1]["messages"]
    assert correction_messages[-1]["role"] == "user"
    assert "JSON Schema" in correction_messages[-1]["content"]
    assert "不是合法 JSON" in correction_messages[-1]["content"]
    # 两次模型调用的 usage/事件都保留。
    assert result.metrics.llm_calls == 2
    events = [event.kind for event in result.events]
    assert events.count("assistant_message") == 2
    assert events[-1] == "finish"


async def test_runtime_retries_after_schema_mismatch():
    gateway = FakeGateway(
        [
            (json.dumps({"name": 123}), []),
            (json.dumps({"name": "Bob"}), []),
        ]
    )
    result = await run(_agent(retries=1), _messages(), gateway, CONFIG, CTX)
    assert result.structured_output == {"name": "Bob"}
    assert "$.name" in gateway.seen[1]["messages"][-1]["content"]


async def test_runtime_invalid_after_retries_returns_error_stop_reason():
    gateway = FakeGateway(
        [
            ("not json", []),
            (json.dumps({"name": 1}), []),
        ]
    )
    result = await run(_agent(retries=1), _messages(), gateway, CONFIG, CTX)

    assert result.stop_reason == "structured_output_invalid"
    assert result.structured_output is None
    assert result.reply == STRUCTURED_OUTPUT_INVALID_TEXT
    assert result.diagnostics["structured_output_error"]
    assert "$.name" in result.diagnostics["structured_output_error"]
    finish = result.events[-1]
    assert finish.kind == "finish"
    assert finish.stop_reason == "structured_output_invalid"
    assert len(gateway.seen) == 2


async def test_runtime_zero_retries_stops_after_first_invalid():
    gateway = FakeGateway([("not json", [])])
    result = await run(_agent(retries=0), _messages(), gateway, CONFIG, CTX)
    assert result.stop_reason == "structured_output_invalid"
    assert len(gateway.seen) == 1


async def test_runtime_structured_output_with_tool_loop_and_streaming():
    async def execute(spec, arguments, ctx):
        return Observation(ok=True, text='{"name": "Alice"}')

    source = StaticToolSource(
        "static",
        [ToolSpec(name="lookup", description="查询")],
        execute,
    )
    gateway = FakeGateway(
        [
            ("", [{"name": "lookup", "arguments": {}, "id": "c1"}]),
            (json.dumps({"name": "Alice"}), []),
        ]
    )
    result = await run(_agent(tools=[source]), _messages(), gateway, CONFIG, CTX)
    assert result.structured_output == {"name": "Alice"}
    assert result.executed_tools == ["lookup"]
    assert all(seen["config"].response_format["type"] == "json_schema" for seen in gateway.seen)

    stream_gateway = FakeGateway(
        [
            ("not json", []),
            (json.dumps({"name": "Stream"}), []),
        ]
    )
    chunks: list[str] = []

    async def sink(text, agent_name):
        chunks.append(text)

    stream_result = await run(
        _agent(retries=1), _messages(), stream_gateway, CONFIG, CTX, token_sink=sink
    )
    assert stream_result.structured_output == {"name": "Stream"}
    assert "".join(chunks).endswith(json.dumps({"name": "Stream"}))
    assert len(stream_gateway.stream_seen) == 2


async def test_runtime_structured_retry_correction_not_kept_in_checkpoint():
    from langgraph.checkpoint.memory import InMemorySaver

    gateway = FakeGateway(
        [
            ("not json", []),
            (json.dumps({"name": "Alice"}), []),
        ]
    )
    saver = InMemorySaver()
    result = await run(
        _agent(retries=1),
        _messages(),
        gateway,
        CONFIG,
        CTX,
        checkpointer=saver,
        thread_id="thread-structured",
    )
    assert result.structured_output == {"name": "Alice"}
    tup = await saver.aget_tuple({"configurable": {"thread_id": "thread-structured"}})
    checkpoint = tup.checkpoint if tup is not None else {}
    messages = checkpoint.get("channel_values", {}).get("messages", [])
    contents = [str(getattr(message, "content", "")) for message in messages]
    assert not any("JSON Schema" in content for content in contents)
    assert "not json" not in contents


async def test_runtime_structured_output_model_error_still_raises():
    class FailingGateway:
        async def chat(self, messages, tools, config):
            raise LLMGatewayError("network", "boom")

    with pytest.raises(LLMGatewayError):
        await run(_agent(), _messages(), FailingGateway(), CONFIG, CTX)
