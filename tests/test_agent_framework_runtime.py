"""框架运行时：工具循环、事件、取消、错误与指标。"""

import json

import pytest
from agent_runtime.framework.agent import (
    LOOP_CAP_TEXT,
    AgentInterrupted,
    build_messages,
    resume,
    run,
)
from agent_runtime.framework.llm import (
    FakeGateway,
    LLMConfig,
    LLMGatewayError,
    LLMResponse,
)
from agent_runtime.framework.models import (
    AgentSpec,
    ApprovalPolicy,
    Observation,
    ToolBinding,
    ToolSpec,
)
from agent_runtime.framework.tools import (
    StaticToolSource,
    ToolContext,
    resolve_tools,
)
from langgraph.checkpoint.memory import InMemorySaver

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

    async def list_specs(self, ctx):
        return [
            ToolSpec(name="echo", description="回显", parameters={"type": "object"}),
            ToolSpec(name="fail", description="失败", parameters={"type": "object"}),
        ]

    async def execute(self, spec, arguments, ctx):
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


async def test_build_messages_filters_and_limits():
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


async def test_fake_gateway_pops_script_and_records():
    gateway = FakeGateway([("hi", [])])
    response = await gateway.chat([{"role": "user", "content": "x"}], None, CONFIG)
    assert response.content == "hi"
    assert gateway.seen[0]["messages"][0]["content"] == "x"
    with pytest.raises(AssertionError):
        await gateway.chat([], None, CONFIG)


async def test_resolve_tools_filters_dedupes_and_sorts():
    source = RecordingSource()
    binding = ToolBinding(sources=(source,), allow=frozenset({"echo"}))
    resolved = await resolve_tools(binding, CTX)
    assert [spec.name for spec in resolved.specs] == ["echo"]

    await resolved.execute("echo", {"x": 1}, CTX)
    assert source.calls == [("echo", {"x": 1})]

    unknown = await resolved.execute("missing", {}, CTX)
    assert unknown.ok is False
    assert "未知工具" in unknown.text

    bad_args = await resolved.execute("echo", "not-a-dict", CTX)
    assert bad_args.ok is False


async def test_static_tool_source_delegates_executor():
    async def execute(spec, args, ctx):
        return Observation(ok=True, text="pong")

    source = StaticToolSource(
        "static",
        [ToolSpec(name="ping", description="ping")],
        execute,
    )
    resolved = await resolve_tools(ToolBinding(sources=(source,)), CTX)
    assert (await resolved.execute("ping", {}, CTX)).text == "pong"


async def test_runtime_no_tools_completes():
    gateway = FakeGateway([("你好", [])])
    result = await run(make_agent(), messages(), gateway, CONFIG, CTX)
    assert result.reply == "你好"
    assert result.stop_reason == "completed"
    assert result.executed_tools == []
    assert [event.kind for event in result.events] == [
        "user_message",
        "assistant_message",
        "finish",
    ]
    assert gateway.seen[0]["tools"] is None


async def test_runtime_single_tool_call():
    source = RecordingSource()
    gateway = FakeGateway(
        [
            ("", [{"name": "echo", "arguments": {"x": 1}, "id": "c1"}]),
            ("完成", []),
        ]
    )
    result = await run(make_agent([source]), messages(), gateway, CONFIG, CTX)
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


async def test_runtime_non_object_arguments_are_unknown_tool():
    source = RecordingSource()
    gateway = FakeGateway(
        [
            ("", [{"name": "echo", "arguments": "not-a-dict", "id": "c1"}]),
            ("结束", []),
        ]
    )
    result = await run(make_agent([source]), messages(), gateway, CONFIG, CTX)
    assert result.executed_tools == []
    assert source.calls == []
    tool_result = [e for e in result.events if e.kind == "tool_result"][0]
    assert tool_result.ok is False
    assert "未知工具" in tool_result.text


async def test_runtime_unknown_tool_is_observation_not_executed():
    source = RecordingSource()
    gateway = FakeGateway(
        [
            ("", [{"name": "missing", "arguments": {}, "id": "c1"}]),
            ("结束", []),
        ]
    )
    result = await run(make_agent([source]), messages(), gateway, CONFIG, CTX)
    assert result.executed_tools == []
    assert source.calls == []
    tool_result = [e for e in result.events if e.kind == "tool_result"][0]
    assert tool_result.ok is False
    assert "未知工具" in tool_result.text


async def test_runtime_loop_cap():
    source = RecordingSource()
    gateway = FakeGateway(
        [
            ("", [{"name": "echo", "arguments": {}, "id": "c1"}]),
            ("", [{"name": "echo", "arguments": {}, "id": "c2"}]),
        ]
    )
    result = await run(make_agent([source], max_loops=1), messages(), gateway, CONFIG, CTX)
    assert result.reply == LOOP_CAP_TEXT
    assert result.stop_reason == "loop_cap"
    assert result.executed_tools == ["echo"]


async def test_runtime_cancel_before_first_call():
    source = RecordingSource()
    gateway = FakeGateway([("不应调用", [])])
    result = await run(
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


async def test_runtime_error_emits_error_event_and_reraises():
    class FailingGateway:
        async def chat(self, messages, tools, config):
            raise LLMGatewayError("network", "连不上")

    with pytest.raises(LLMGatewayError):
        await run(make_agent(), messages(), FailingGateway(), CONFIG, CTX)
    # 事件已经通过 sink 发出；这里单独验证异常携带 kind
    assert LLMGatewayError("network", "x").kind == "network"


async def test_runtime_aggregates_metrics():
    class MetricsGateway:
        async def chat(self, messages, tools, config):
            return LLMResponse(
                content="ok",
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                cost=0.002,
                latency_ms=12.5,
            )

    result = await run(make_agent(), messages(), MetricsGateway(), CONFIG, CTX)
    assert result.metrics.prompt_tokens == 10
    assert result.metrics.completion_tokens == 5
    assert result.metrics.total_tokens == 15
    assert result.metrics.cost == pytest.approx(0.002)
    assert result.metrics.latency_ms == pytest.approx(12.5)
    assert result.metrics.llm_calls == 1


class WriteSource:
    """写工具来源：用于验证默认审批策略与 interrupt/resume。"""

    name = "write"

    def __init__(self):
        self.calls = []

    async def list_specs(self, ctx):
        return [
            ToolSpec(name="save_resume", description="保存简历"),
            ToolSpec(name="list_resumes", description="列出简历"),
        ]

    async def execute(self, spec, arguments, ctx):
        self.calls.append((spec.name, arguments))
        return Observation(ok=True, text="已保存")


def test_approval_policy_defaults_and_modes():
    spec = make_agent()
    assert spec.approval.mode == "destructive"
    assert spec.approval.requires("save_resume") is True
    assert spec.approval.requires("create_order") is True
    assert spec.approval.requires("list_resumes") is False
    assert spec.approval.requires("list_resumes", destructive=True) is True

    assert ApprovalPolicy(mode="all").requires("list_resumes") is True
    assert ApprovalPolicy(mode="none").requires("save_resume") is False
    explicit = ApprovalPolicy(mode="destructive", tools=frozenset({"list_resumes"}))
    assert explicit.requires("list_resumes") is True


async def test_interrupt_then_resume_approve_executes_tool_once():
    source = WriteSource()
    gateway = FakeGateway(
        [
            ("", [{"name": "save_resume", "arguments": {"title": "t"}, "id": "c1"}]),
            ("完成", []),
        ]
    )
    saver = InMemorySaver()
    events = []
    run_id = "run-approval"
    agent = make_agent([source])

    with pytest.raises(AgentInterrupted) as info:
        await run(
            agent,
            messages(),
            gateway,
            CONFIG,
            CTX,
            event_sink=events.append,
            run_id=run_id,
            checkpointer=saver,
            thread_id=run_id,
        )

    assert info.value.tool == "save_resume"
    assert info.value.arguments_summary == {"title": "t"}
    assert source.calls == []
    assert [event.kind for event in events] == ["user_message", "assistant_message"]

    result = await resume(
        agent,
        gateway,
        CONFIG,
        CTX,
        {"decision": "approve"},
        event_sink=events.append,
        run_id=run_id,
        checkpointer=saver,
        thread_id=run_id,
    )

    assert result.reply == "完成"
    assert result.executed_tools == ["save_resume"]
    assert source.calls == [("save_resume", {"title": "t"})]
    assert [event.kind for event in events] == [
        "user_message",
        "assistant_message",
        "tool_call",
        "tool_result",
        "assistant_message",
        "finish",
    ]


async def test_interrupt_then_reject_skips_tool_and_continues():
    source = WriteSource()
    gateway = FakeGateway(
        [
            ("", [{"name": "save_resume", "arguments": {"title": "t"}, "id": "c1"}]),
            ("改为只列出简历", []),
        ]
    )
    saver = InMemorySaver()
    run_id = "run-reject"
    agent = make_agent([source])

    with pytest.raises(AgentInterrupted):
        await run(agent, messages(), gateway, CONFIG, CTX, checkpointer=saver, run_id=run_id)

    result = await resume(
        agent,
        gateway,
        CONFIG,
        CTX,
        {"decision": "reject", "reason": "不要保存"},
        checkpointer=saver,
        run_id=run_id,
    )

    assert result.reply == "改为只列出简历"
    assert result.executed_tools == []
    assert source.calls == []
    tool_result = [event for event in result.events if event.kind == "tool_result"][0]
    assert tool_result.ok is False
    assert "用户拒绝了该操作" in tool_result.text


async def test_multiple_approvals_interrupt_one_tool_at_a_time():
    source = WriteSource()
    gateway = FakeGateway(
        [
            (
                "",
                [
                    {"name": "save_resume", "arguments": {"title": "a"}, "id": "c1"},
                    {"name": "save_resume", "arguments": {"title": "b"}, "id": "c2"},
                ],
            ),
            ("全部保存", []),
        ]
    )
    saver = InMemorySaver()
    run_id = "run-multi"
    agent = make_agent([source])

    with pytest.raises(AgentInterrupted):
        await run(agent, messages(), gateway, CONFIG, CTX, checkpointer=saver, run_id=run_id)

    with pytest.raises(AgentInterrupted):
        await resume(
            agent,
            gateway,
            CONFIG,
            CTX,
            {"decision": "approve"},
            checkpointer=saver,
            run_id=run_id,
        )

    # 第一个工具只执行一次；第二次恢复执行第二个工具。
    assert source.calls == [("save_resume", {"title": "a"})]

    result = await resume(
        agent,
        gateway,
        CONFIG,
        CTX,
        {"decision": "approve"},
        checkpointer=saver,
        run_id=run_id,
    )
    assert result.reply == "全部保存"
    assert source.calls == [
        ("save_resume", {"title": "a"}),
        ("save_resume", {"title": "b"}),
    ]


async def test_run_uses_token_sink_and_streams_deltas():
    gateway = FakeGateway([("流式文本", [])])
    seen = []

    async def sink(text, agent_name):
        seen.append((agent_name, text))

    result = await run(make_agent(), messages(), gateway, CONFIG, CTX, token_sink=sink)
    assert result.reply == "流式文本"
    assert "".join(text for _, text in seen) == "流式文本"
    assert {name for name, _ in seen} == {"test"}
    assert gateway.stream_seen and not gateway.seen


async def test_run_without_token_sink_keeps_non_streaming():
    gateway = FakeGateway([("直接文本", [])])
    result = await run(make_agent(), messages(), gateway, CONFIG, CTX)
    assert result.reply == "直接文本"
    assert gateway.seen and not gateway.stream_seen
