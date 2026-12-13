"""多 agent 编排：delegate、handoff、事件归属与深度限制。"""

from agent_runtime.framework.llm import LLMConfig, LLMResponse
from agent_runtime.framework.models import AgentSpec, Usage
from agent_runtime.framework.orchestration import (
    _add_usage,
    _merge_diagnostics,
    _merge_reasoning,
    run_orchestrated,
)
from agent_runtime.framework.tools import ToolContext

from tests.fakes import FakeGateway

CONFIG = LLMConfig(provider="deepseek", base_url="", api_key="k", model="m", temperature=0.3)
CTX = ToolContext(
    token="t",
    tool_bridge_url="http://client",
    user_id=1,
    session_id="s1",
    agent_name="planning",
)


def messages():
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "请完成任务"},
    ]


def agent(name, prompt="p"):
    return AgentSpec(name=name, title=name, system_prompt=prompt)


def test_add_usage_includes_cache_fields():
    first = Usage(
        prompt_tokens=10,
        cache_hit_tokens=4,
        cache_miss_tokens=6,
        cache_write_tokens=1,
    )
    second = Usage(
        prompt_tokens=5,
        cache_hit_tokens=1,
        cache_miss_tokens=4,
    )
    total = _add_usage(first, second)
    assert total.cache_hit_tokens == 5
    assert total.cache_miss_tokens == 10
    assert total.cache_write_tokens == 1


def test_merge_diagnostics_keeps_primary_prefix_and_merges_reasons():
    parent = {
        "prefix_signature": "parent",
        "memory_signature": "memory",
        "cache_reset_reasons": ["compression"],
    }
    child = {
        "prefix_signature": "child",
        "model": "deepseek-reasoner",
        "cache_reset_reasons": ["memory_changed", "compression"],
    }
    merged = _merge_diagnostics(child, parent)
    assert merged["prefix_signature"] == "child"
    assert merged["memory_signature"] == "memory"
    assert merged["model"] == "deepseek-reasoner"
    assert merged["cache_reset_reasons"] == ["memory_changed", "compression"]


async def test_delegate_runs_child_and_attributes_events():
    planner = agent("planner")
    executor = agent("executor")
    registry = {"planner": planner, "executor": executor}
    events = []
    gateway = FakeGateway(
        [
            (
                "",
                [
                    {
                        "name": "delegate",
                        "arguments": {"agent": "executor", "task": "做"},
                        "id": "d1",
                    }
                ],
            ),
            ("执行结果", []),
            ("计划完成", []),
        ]
    )

    result = await run_orchestrated(
        planner,
        messages(),
        gateway,
        CONFIG,
        CTX,
        registry,
        event_sink=events.append,
        run_id="run-1",
    )

    assert result.reply == "计划完成"
    assert "delegate" in result.executed_tools
    child_events = [event for event in result.events if event.agent == "executor"]
    assert child_events
    assert all(event.parent_run_id == "run-1" for event in child_events)
    assert events  # sink 收到父子事件


async def test_handoff_switches_to_target_and_emits_event():
    planning = agent("planning")
    executor = agent("executor")
    registry = {"planning": planning, "executor": executor}
    gateway = FakeGateway(
        [
            (
                "",
                [
                    {
                        "name": "handoff",
                        "arguments": {"agent": "executor", "reason": "交给执行"},
                        "id": "h1",
                    }
                ],
            ),
            ("已交接", []),
            ("执行完成", []),
        ]
    )

    result = await run_orchestrated(
        planning, messages(), gateway, CONFIG, CTX, registry, run_id="run-2"
    )

    assert result.reply == "执行完成"
    assert result.handoff_to == "executor"
    assert any(event.kind == "handoff" for event in result.events)
    assert any(event.kind == "finish" and event.agent == "executor" for event in result.events)


async def test_delegate_depth_limit():
    planner = agent("planner")
    executor = agent("executor")
    registry = {"planner": planner, "executor": executor}
    gateway = FakeGateway(
        [
            # planner 交给 executor
            (
                "",
                [
                    {
                        "name": "delegate",
                        "arguments": {"agent": "executor", "task": "一层"},
                        "id": "d1",
                    }
                ],
            ),
            # executor 再想交给 executor：超过 max_depth=1
            (
                "",
                [
                    {
                        "name": "delegate",
                        "arguments": {"agent": "executor", "task": "二层"},
                        "id": "d2",
                    }
                ],
            ),
            # executor 收到错误观察后结束
            ("一层完成", []),
            # planner 收尾
            ("计划完成", []),
        ]
    )

    result = await run_orchestrated(
        planner,
        messages(),
        gateway,
        CONFIG,
        CTX,
        registry,
        run_id="run-3",
        max_depth=1,
    )

    assert result.reply == "计划完成"
    tool_results = [event for event in result.events if event.kind == "tool_result"]
    assert any("深度超过上限" in event.text for event in tool_results)


async def test_handoff_limit():
    planning = agent("planning")
    executor = agent("executor")
    registry = {"planning": planning, "executor": executor}
    # 每次 handoff 都超限（max_handoffs=0），模型拿到错误观察后结束
    gateway = FakeGateway(
        [
            ("", [{"name": "handoff", "arguments": {"agent": "executor"}, "id": "h1"}]),
            ("交接失败", []),
        ]
    )

    result = await run_orchestrated(
        planning,
        messages(),
        gateway,
        CONFIG,
        CTX,
        registry,
        run_id="run-4",
        max_handoffs=0,
    )

    assert result.reply == "交接失败"
    assert result.handoff_to is None
    tool_results = [event for event in result.events if event.kind == "tool_result"]
    assert any("handoff 次数超过上限" in event.text for event in tool_results)


# ---------------------------------------------------------------------------
# 思考过程合并与 reasoning_sink 透传（design D3）
#
# 网关与适配器（任务 1.1/1.3）已提供 reasoning 解析；这里用真实
# FakeGateway -> 适配器链路验证父子合并与 sink 归属。
# ---------------------------------------------------------------------------


def test_merge_reasoning_skips_empty_and_duplicates():
    assert _merge_reasoning("", None, "甲") == "甲"
    assert _merge_reasoning("甲", " ", "乙", "甲") == "甲\n\n乙"
    assert _merge_reasoning(None, "") == ""


async def test_delegate_merges_parent_and_child_reasoning():
    planner = agent("planner")
    executor = agent("executor")
    registry = {"planner": planner, "executor": executor}
    gateway = FakeGateway(
        [
            LLMResponse(
                content="",
                reasoning="规划思考",
                tool_calls=[
                    {
                        "name": "delegate",
                        "arguments": {"agent": "executor", "task": "做"},
                        "id": "d1",
                    }
                ],
            ),
            LLMResponse(content="执行结果", reasoning="执行思考"),
            LLMResponse(content="计划完成"),
        ]
    )

    result = await run_orchestrated(
        planner, messages(), gateway, CONFIG, CTX, registry, run_id="run-r1"
    )

    assert result.reply == "计划完成"
    assert result.reasoning == "规划思考\n\n执行思考"
    # 思考不混入正文。
    assert "思考" not in result.reply


async def test_handoff_merges_parent_and_child_reasoning():
    planning = agent("planning")
    executor = agent("executor")
    registry = {"planning": planning, "executor": executor}
    gateway = FakeGateway(
        [
            LLMResponse(
                content="",
                reasoning="父思考",
                tool_calls=[
                    {
                        "name": "handoff",
                        "arguments": {"agent": "executor", "reason": "交给执行"},
                        "id": "h1",
                    }
                ],
            ),
            # handoff 工具执行后父图会再调用一次模型收尾，然后才进入交接子图。
            LLMResponse(content="已交接"),
            LLMResponse(content="执行完成", reasoning="子思考"),
        ]
    )

    result = await run_orchestrated(
        planning, messages(), gateway, CONFIG, CTX, registry, run_id="run-r2"
    )

    assert result.reply == "执行完成"
    assert result.reasoning == "父思考\n\n子思考"


async def test_handoff_error_keeps_parent_reasoning():
    planning = agent("planning")
    executor = agent("executor")
    registry = {"planning": planning, "executor": executor}
    gateway = FakeGateway(
        [
            LLMResponse(
                content="",
                reasoning="父思考",
                tool_calls=[{"name": "handoff", "arguments": {"agent": "executor"}, "id": "h1"}],
            ),
            # handoff 工具执行后父图会再调用一次模型收尾。
            LLMResponse(content="已交接"),
            # 子 agent 的模型脚本耗尽 -> 子运行抛错，走 handoff error 分支。
        ]
    )

    result = await run_orchestrated(
        planning, messages(), gateway, CONFIG, CTX, registry, run_id="run-r3"
    )

    assert result.stop_reason == "error"
    assert "执行失败" in result.reply
    assert result.reasoning == "父思考"


async def test_orchestrated_propagates_reasoning_sink_to_parent_and_child():
    planner = agent("planner")
    executor = agent("executor")
    registry = {"planner": planner, "executor": executor}
    gateway = FakeGateway(
        [
            LLMResponse(
                content="",
                reasoning="父想",
                tool_calls=[
                    {
                        "name": "delegate",
                        "arguments": {"agent": "executor", "task": "做"},
                        "id": "d1",
                    }
                ],
            ),
            LLMResponse(content="执行结果", reasoning="子想"),
            LLMResponse(content="计划完成"),
        ]
    )
    seen = []

    async def sink(text, agent_name):
        seen.append((text, agent_name))

    await run_orchestrated(
        planner,
        messages(),
        gateway,
        CONFIG,
        CTX,
        registry,
        run_id="run-r4",
        token_sink=lambda text, name: None,
        reasoning_sink=sink,
    )

    # 父/子 agent 共用同一 sink，但 agent_name 由各自运行时补齐。
    assert seen == [("父想", "planner"), ("子想", "executor")]


async def test_orchestrated_propagates_usage_sink_to_parent_and_child():
    planner = agent("planner")
    executor = agent("executor")
    registry = {"planner": planner, "executor": executor}
    gateway = FakeGateway(
        [
            LLMResponse(
                content="",
                tool_calls=[
                    {
                        "name": "delegate",
                        "arguments": {"agent": "executor", "task": "做"},
                        "id": "d1",
                    }
                ],
                usage={"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11},
                latency_ms=1.0,
            ),
            LLMResponse(
                content="执行结果",
                usage={"prompt_tokens": 20, "completion_tokens": 2, "total_tokens": 22},
                latency_ms=2.0,
            ),
            LLMResponse(
                content="计划完成",
                usage={"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                latency_ms=3.0,
            ),
        ]
    )
    seen = []

    async def sink(delta, agent_name):
        seen.append((delta.prompt_tokens, agent_name))

    await run_orchestrated(
        planner,
        messages(),
        gateway,
        CONFIG,
        CTX,
        registry,
        run_id="run-usage",
        usage_sink=sink,
    )

    assert seen == [(10, "planner"), (20, "executor"), (5, "planner")]
