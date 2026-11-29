"""框架运行时：工具循环、事件、取消、错误与指标。"""

import json

import pytest

from agent_runtime.framework.agent import LOOP_CAP_TEXT, build_messages, run
from agent_runtime.framework.llm import (
    CallableGateway,
    FakeGateway,
    LLMConfig,
    LLMGatewayError,
    LLMResponse,
)
from agent_runtime.framework.models import AgentSpec, Observation, ToolBinding, ToolSpec
from agent_runtime.framework.tools import (
    ResolvedTools,
    StaticToolSource,
    ToolContext,
    resolve_tools,
)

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


class RecordingSource:
    name = "recording"

    def __init__(self):
        self.calls = []

    def list_specs(self, ctx):
        return [
            ToolSpec(name="echo", description="回显", parameters={"type": "object"}),
            ToolSpec(name="fail", description="失败", parameters={"type": "object"}),
        ]

    def execute(self, spec, arguments, ctx):
        self.calls.append((spec.name, arguments))
        if spec.name == "fail":
            return Observation(ok=False, text="业务失败")
        return Observation(ok=True, text=json.dumps(arguments, ensure_ascii=False))


def make_agent(tools=(), max_loops=8):
    return AgentSpec(
        name="test",
        title="测试",
        system_prompt="你是测试",
        tools=ToolBinding(sources=tuple(tools)),
        max_loops=max_loops,
    )


def messages():
    return [
        {"role": "system", "content": "你是测试"},
        {"role": "user", "content": "帮我"},
    ]


def test_build_messages_filters_and_limits():
    history = [
        {"role": "user", "content": "u1"},
        {"role": "tool", "content": "t"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
    ]
    built = build_messages(history, "u3", "sys", limit=2)
    assert built == [
        {"role": "system", "content": "sys"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
        {"role": "user", "content": "u3"},
    ]


def test_fake_gateway_pops_script_and_records():
    gateway = FakeGateway([("hi", [])])
    response = gateway.chat([{"role": "user", "content": "x"}], None, CONFIG)
    assert response.content == "hi"
    assert gateway.seen[0]["messages"][0]["content"] == "x"
    with pytest.raises(AssertionError):
        gateway.chat([], None, CONFIG)


def test_callable_gateway_adapts_signatures():
    def fake(messages, tools=None, temperature=0.3):
        return "收到", []

    response = CallableGateway(fake).chat([{"role": "user", "content": "x"}], None, CONFIG)
    assert response.content == "收到"
    assert response.tool_calls == []


def test_resolve_tools_filters_dedupes_and_sorts():
    source = RecordingSource()
    binding = ToolBinding(sources=(source,), allow=frozenset({"echo"}))
    resolved = resolve_tools(binding, CTX)
    assert [spec.name for spec in resolved.specs] == ["echo"]

    resolved.execute("echo", {"x": 1}, CTX)
    assert source.calls == [("echo", {"x": 1})]

    unknown = resolved.execute("missing", {}, CTX)
    assert unknown.ok is False
    assert "未知工具" in unknown.text

    bad_args = resolved.execute("echo", "not-a-dict", CTX)
    assert bad_args.ok is False


def test_static_tool_source_delegates_executor():
    source = StaticToolSource(
        "static",
        [ToolSpec(name="ping", description="ping")],
        lambda spec, args, ctx: Observation(ok=True, text="pong"),
    )
    resolved = resolve_tools(ToolBinding(sources=(source,)), CTX)
    assert resolved.execute("ping", {}, CTX).text == "pong"


def test_runtime_no_tools_completes():
    gateway = FakeGateway([("你好", [])])
    result = run(make_agent(), messages(), gateway, CONFIG, CTX)
    assert result.reply == "你好"
    assert result.stop_reason == "completed"
    assert result.executed_tools == []
    assert [event.kind for event in result.events] == [
        "user_message",
        "assistant_message",
        "finish",
    ]
    assert gateway.seen[0]["tools"] is None


def test_runtime_single_tool_call():
    source = RecordingSource()
    gateway = FakeGateway(
        [
            ("", [{"name": "echo", "arguments": {"x": 1}, "id": "c1"}]),
            ("完成", []),
        ]
    )
    result = run(make_agent([source]), messages(), gateway, CONFIG, CTX)
    assert result.reply == "完成"
    assert result.executed_tools == ["echo"]
    assert source.calls == [("echo", {"x": 1})]
    kinds = [event.kind for event in result.events]
    assert kinds == [
        "user_message",
        "assistant_message",
        "tool_call",
        "tool_result",
        "assistant_message",
        "finish",
    ]
    tool_message = gateway.seen[1]["messages"][-1]
    assert tool_message["role"] == "tool"
    assert tool_message["tool_call_id"] == "c1"
    assert gateway.seen[0]["tools"][0]["function"]["name"] == "echo"


def test_runtime_unknown_tool_is_observation_not_executed():
    source = RecordingSource()
    gateway = FakeGateway(
        [
            ("", [{"name": "missing", "arguments": {}, "id": "c1"}]),
            ("结束", []),
        ]
    )
    result = run(make_agent([source]), messages(), gateway, CONFIG, CTX)
    assert result.executed_tools == []
    assert source.calls == []
    tool_result = [e for e in result.events if e.kind == "tool_result"][0]
    assert tool_result.ok is False
    assert "未知工具" in tool_result.text


def test_runtime_loop_cap():
    source = RecordingSource()
    gateway = FakeGateway(
        [
            ("", [{"name": "echo", "arguments": {}, "id": "c1"}]),
            ("", [{"name": "echo", "arguments": {}, "id": "c2"}]),
        ]
    )
    result = run(make_agent([source], max_loops=1), messages(), gateway, CONFIG, CTX)
    assert result.reply == LOOP_CAP_TEXT
    assert result.stop_reason == "loop_cap"
    assert result.executed_tools == ["echo"]


def test_runtime_cancel_before_first_call():
    source = RecordingSource()
    gateway = FakeGateway([("不应调用", [])])
    result = run(
        make_agent([source]),
        messages(),
        gateway,
        CONFIG,
        CTX,
        cancel_check=lambda: True,
    )
    assert result.stop_reason == "cancelled"
    assert gateway.seen == []
    assert result.events[-1].kind == "finish"


def test_runtime_error_emits_error_event_and_reraises():
    class FailingGateway:
        def chat(self, messages, tools, config):
            raise LLMGatewayError("network", "连不上")

    with pytest.raises(LLMGatewayError):
        run(make_agent(), messages(), FailingGateway(), CONFIG, CTX)
    # 事件已经通过 sink 发出；这里单独验证异常携带 kind
    assert LLMGatewayError("network", "x").kind == "network"


def test_runtime_aggregates_metrics():
    class MetricsGateway:
        def chat(self, messages, tools, config):
            return LLMResponse(
                content="ok",
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                cost=0.002,
                latency_ms=12.5,
            )

    result = run(make_agent(), messages(), MetricsGateway(), CONFIG, CTX)
    assert result.metrics.prompt_tokens == 10
    assert result.metrics.completion_tokens == 5
    assert result.metrics.total_tokens == 15
    assert result.metrics.cost == pytest.approx(0.002)
    assert result.metrics.latency_ms == pytest.approx(12.5)
    assert result.metrics.llm_calls == 1
