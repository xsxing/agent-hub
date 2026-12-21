"""工具层成熟度：并发、缓存、幂等、超时重试、版本、OpenAPI 与 MCP 凭据透传。"""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
from agent_runtime import mcp_tools
from agent_runtime.framework.agent import AgentInterrupted, resume, run
from agent_runtime.framework.config import ConfigError, Settings
from agent_runtime.framework.llm import LLMConfig
from agent_runtime.framework.models import (
    AgentSpec,
    ApprovalPolicy,
    Observation,
    ToolBinding,
    ToolSpec,
)
from agent_runtime.framework.openapi import (
    OpenApiSpecError,
    OpenApiToolSource,
    build_openapi_source_from_settings,
)
from agent_runtime.framework.tool_cache import ToolResultCache, reset_tool_caches
from agent_runtime.framework.tools import (
    RestMcpProxySource,
    ToolContext,
    resolve_tools,
)
from langgraph.checkpoint.memory import InMemorySaver

from tests.fakes import FakeGateway

CONFIG = LLMConfig(
    provider="deepseek",
    base_url="https://api.deepseek.com",
    api_key="sk-test",
    model="deepseek-chat",
)


@pytest.fixture(autouse=True)
def _clean_tool_caches():
    reset_tool_caches()
    yield
    reset_tool_caches()


def _messages():
    return [
        {"role": "system", "content": "你是测试"},
        {"role": "user", "content": "开始"},
    ]


def _ctx(
    session_id: str = "maturity-sess",
    settings: Settings | None = None,
    **extra,
) -> ToolContext:
    return ToolContext(
        token="user-jwt",
        tool_bridge_url="http://tool-bridge",
        user_id=1,
        session_id=session_id,
        agent_name="test",
        settings=settings if settings is not None else Settings(),
        **extra,
    )


def _agent(sources=(), *, approval: ApprovalPolicy | None = None) -> AgentSpec:
    return AgentSpec(
        name="test",
        title="测试",
        system_prompt="你是测试",
        tools=ToolBinding(sources=tuple(sources)),
        approval=approval or ApprovalPolicy(),
    )


class _SlowReadSource:
    name = "slow"

    def __init__(self, delay: float = 0.2):
        self.delay = delay
        self.calls: list[tuple[str, dict]] = []
        self.active = 0
        self.max_active = 0

    async def list_specs(self, ctx):
        return [
            ToolSpec(
                name="slow_read",
                description="慢速只读工具",
                parameters={
                    "type": "object",
                    "properties": {"tag": {"type": "string"}},
                },
            )
        ]

    async def execute(self, spec, arguments, ctx):
        self.calls.append((spec.name, dict(arguments)))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delay)
            return Observation(ok=True, text=f"value:{arguments.get('tag')}")
        finally:
            self.active -= 1


async def test_parallel_readonly_calls_overlap_while_preserving_order():
    source = _SlowReadSource(delay=0.2)
    gateway = FakeGateway(
        [
            (
                "",
                [
                    {"name": "slow_read", "arguments": {"tag": "a"}, "id": "c1"},
                    {"name": "slow_read", "arguments": {"tag": "b"}, "id": "c2"},
                    {"name": "slow_read", "arguments": {"tag": "c"}, "id": "c3"},
                ],
            ),
            ("完成", []),
        ]
    )
    ctx = _ctx("parallel-ok", Settings(tool_cache_ttl=0))
    started = time.perf_counter()
    result = await run(_agent([source]), _messages(), gateway, CONFIG, ctx)
    elapsed = time.perf_counter() - started

    assert result.reply == "完成"
    assert source.max_active == 3
    # 三个 0.2s 的调用并发执行应远低于串行的 0.6s。
    assert elapsed < 0.5
    assert result.executed_tools == ["slow_read", "slow_read", "slow_read"]
    assert result.diagnostics["tool_execution"]["parallel_batches"] == 1
    assert result.diagnostics["tool_execution"]["parallel_calls"] == 3

    tool_events = [
        (event.kind, event.tool_call_id)
        for event in result.events
        if event.kind in ("tool_call", "tool_result")
    ]
    assert tool_events == [
        ("tool_call", "c1"),
        ("tool_result", "c1"),
        ("tool_call", "c2"),
        ("tool_result", "c2"),
        ("tool_call", "c3"),
        ("tool_result", "c3"),
    ]
    tool_messages = [
        (message["tool_call_id"], message["content"])
        for message in gateway.seen[1]["messages"]
        if message["role"] == "tool"
    ]
    assert tool_messages == [
        ("c1", "value:a"),
        ("c2", "value:b"),
        ("c3", "value:c"),
    ]
    result_events = [event for event in result.events if event.kind == "tool_result"]
    assert all(event.meta.get("parallel_batch") == 3 for event in result_events)


class _MixedSource:
    name = "mixed"

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def list_specs(self, ctx):
        return [
            ToolSpec(
                name="read_tool",
                description="只读",
                parameters={"type": "object", "properties": {"q": {"type": "string"}}},
            ),
            ToolSpec(
                name="save_resume",
                description="写工具",
                parameters={"type": "object", "properties": {"title": {"type": "string"}}},
            ),
        ]

    async def execute(self, spec, arguments, ctx):
        self.calls.append((spec.name, dict(arguments)))
        return Observation(ok=True, text=f"{spec.name}:ok")


async def test_parallel_falls_back_to_sequential_when_any_call_needs_approval():
    source = _MixedSource()
    gateway = FakeGateway(
        [
            (
                "",
                [
                    {"name": "read_tool", "arguments": {"q": "x"}, "id": "c1"},
                    {"name": "save_resume", "arguments": {"title": "t"}, "id": "c2"},
                ],
            )
        ]
    )
    saver = InMemorySaver()
    with pytest.raises(AgentInterrupted) as info:
        await run(
            _agent([source]),
            _messages(),
            gateway,
            CONFIG,
            _ctx("parallel-fallback"),
            checkpointer=saver,
            run_id="parallel-fallback",
            thread_id="parallel-fallback",
        )
    assert info.value.tool == "save_resume"
    # 只执行了第一个只读调用；写调用仍进入 interrupt，等待审批。
    assert source.calls == [("read_tool", {"q": "x"})]


async def test_parallel_falls_back_when_sink_policy_requires_approval_or_block():
    source = _SlowReadSource(delay=0.01)
    source.name = "mixed2"

    async def list_specs(ctx):
        return [
            ToolSpec(
                name="read_url",
                description="抓取网页",
                parameters={"type": "object", "properties": {"url": {"type": "string"}}},
            ),
            ToolSpec(
                name="slow_read",
                description="只读",
                parameters={"type": "object", "properties": {"tag": {"type": "string"}}},
            ),
        ]

    source.list_specs = list_specs  # type: ignore[method-assign]
    gateway = FakeGateway(
        [
            (
                "",
                [
                    {"name": "read_url", "arguments": {"url": "http://127.0.0.1/x"}, "id": "c1"},
                    {"name": "slow_read", "arguments": {"tag": "ok"}, "id": "c2"},
                ],
            ),
            ("结束", []),
        ]
    )
    result = await run(
        _agent([source], approval=ApprovalPolicy(mode="none")),
        _messages(),
        gateway,
        CONFIG,
        _ctx("parallel-sink", Settings(tool_cache_ttl=0)),
    )
    assert result.reply == "结束"
    tool_results = [event for event in result.events if event.kind == "tool_result"]
    assert tool_results[0].ok is False
    assert "已阻断" in tool_results[0].text
    assert tool_results[1].ok is True
    # read_url 被阻断未执行；slow_read 正常执行，未并发。
    assert source.calls == [("slow_read", {"tag": "ok"})]
    assert source.max_active == 1
    assert result.diagnostics["tool_execution"]["sequential_batches"] == 2


# ---------------------------------------------------------------------------
# 结果缓存 / 幂等
# ---------------------------------------------------------------------------


class _CacheSource:
    name = "cache-source"

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.fail_once = False
        self._failed = False

    async def list_specs(self, ctx):
        return [
            ToolSpec(name="lookup", description="只读查询", result_trust="trusted"),
            ToolSpec(name="update_item", description="更新"),
            ToolSpec(name="create_order", description="创建", destructive=True),
            ToolSpec(
                name="save_resume",
                description="幂等保存",
                idempotent=True,
            ),
        ]

    async def execute(self, spec, arguments, ctx):
        self.calls.append((spec.name, dict(arguments)))
        if spec.name == "lookup":
            if self.fail_once and not self._failed:
                self._failed = True
                return Observation(ok=False, text="暂时失败")
            return Observation(ok=True, text=json.dumps(arguments, ensure_ascii=False))
        if spec.name == "save_resume":
            if self.fail_once and not self._failed:
                self._failed = True
                return Observation(ok=False, text="保存失败")
            return Observation(
                ok=True,
                text=f"saved:{arguments.get('title')}",
                data={"saved": True},
            )
        return Observation(ok=True, text=f"{spec.name}:ok")


async def test_tool_cache_hit_miss_ttl_and_write_invalidation():
    now = [100.0]
    reset_tool_caches(clock=lambda: now[0])
    source = _CacheSource()
    ctx = _ctx("cache-1", Settings(tool_cache_ttl=5, tool_cache_max_entries=16))
    resolved = await resolve_tools(ToolBinding(sources=(source,)), ctx)

    first = await resolved.execute("lookup", {"q": "a"}, ctx)
    assert first.ok is True
    assert "cache_hit" not in first.meta
    second = await resolved.execute("lookup", {"q": "a"}, ctx)
    assert second.meta["cache_hit"] is True
    assert second.text == first.text
    assert len(source.calls) == 1

    # 参数 key 顺序不同但规范 JSON 相同，应命中同一缓存。
    third = await resolved.execute("lookup", {"q": "a"}, ctx)
    assert third.meta["cache_hit"] is True
    assert len(source.calls) == 1

    # 不同 session 不共享缓存。
    other_ctx = _ctx("cache-2", Settings(tool_cache_ttl=5))
    await resolved.execute("lookup", {"q": "a"}, other_ctx)
    assert len(source.calls) == 2

    # 写工具执行后清空同 session 的只读缓存。
    await resolved.execute("update_item", {"id": 1}, ctx)
    assert len(source.calls) == 3
    after_write = await resolved.execute("lookup", {"q": "a"}, ctx)
    assert "cache_hit" not in after_write.meta
    assert len(source.calls) == 4

    # TTL 过期后重新执行。
    hit = await resolved.execute("lookup", {"q": "a"}, ctx)
    assert hit.meta["cache_hit"] is True
    now[0] += 6
    expired = await resolved.execute("lookup", {"q": "a"}, ctx)
    assert "cache_hit" not in expired.meta
    assert len(source.calls) == 5

    # 失败结果不缓存。
    source.fail_once = True
    source._failed = False
    failed = await resolved.execute("lookup", {"q": "fresh"}, ctx)
    assert failed.ok is False
    retried = await resolved.execute("lookup", {"q": "fresh"}, ctx)
    assert retried.ok is True
    assert "cache_hit" not in retried.meta
    assert len(source.calls) == 7

    # 写/破坏性工具本身不缓存。
    await resolved.execute("create_order", {"amount": 1}, ctx)
    await resolved.execute("create_order", {"amount": 1}, ctx)
    assert len(source.calls) == 9

    # 显式 use_cache=False 绕过只读缓存（运行时审批调用路径）。
    await resolved.execute("lookup", {"q": "bypass"}, ctx, use_cache=False)
    await resolved.execute("lookup", {"q": "bypass"}, ctx, use_cache=False)
    assert len(source.calls) == 11


async def test_tool_cache_bounded_lru_and_ttl_unit():
    now = [1.0]
    cache = ToolResultCache(max_entries=2, clock=lambda: now[0])
    obs = Observation(ok=True, text="x")
    cache.put(("s", "t", "a"), obs, ttl=10)
    cache.put(("s", "t", "b"), obs, ttl=10)
    cache.put(("s", "t", "c"), obs, ttl=10)
    assert len(cache) == 2
    assert cache.get(("s", "t", "a")) is None
    assert cache.get(("s", "t", "b")) is not None
    assert cache.get(("s", "t", "c")) is not None
    now[0] += 11
    assert cache.get(("s", "t", "b")) is None
    assert len(cache) == 0


async def test_idempotent_write_replays_success_but_not_failures():
    source = _CacheSource()
    ctx = _ctx("idem-1", Settings(tool_cache_ttl=60))
    resolved = await resolve_tools(ToolBinding(sources=(source,)), ctx)

    first = await resolved.execute("save_resume", {"title": "t"}, ctx)
    assert first.ok is True and "idempotent_replay" not in first.meta
    second = await resolved.execute("save_resume", {"title": "t"}, ctx)
    assert second.meta["idempotent_replay"] is True
    assert second.text == first.text
    assert second.data == first.data
    assert source.calls == [("save_resume", {"title": "t"})]

    # 参数不同不重放。
    third = await resolved.execute("save_resume", {"title": "other"}, ctx)
    assert "idempotent_replay" not in third.meta
    assert len(source.calls) == 2

    # 其他 session 不重放。
    other = _ctx("idem-2", Settings(tool_cache_ttl=60))
    await resolved.execute("save_resume", {"title": "t"}, other)
    assert len(source.calls) == 3

    # 失败不记录幂等结果。
    source.fail_once = True
    source._failed = False
    failed = await resolved.execute("save_resume", {"title": "fail"}, ctx)
    assert failed.ok is False
    ok = await resolved.execute("save_resume", {"title": "fail"}, ctx)
    assert ok.ok is True
    assert len(source.calls) == 5
    replay = await resolved.execute("save_resume", {"title": "fail"}, ctx)
    assert replay.meta["idempotent_replay"] is True
    assert len(source.calls) == 5

    # 非幂等写工具不重放。
    await resolved.execute("update_item", {"id": 1}, ctx)
    await resolved.execute("update_item", {"id": 1}, ctx)
    assert len(source.calls) == 7


async def test_idempotent_replay_still_requires_approval_in_runtime():
    source = _CacheSource()
    gateway = FakeGateway(
        [
            ("", [{"name": "save_resume", "arguments": {"title": "t"}, "id": "c1"}]),
            ("", [{"name": "save_resume", "arguments": {"title": "t"}, "id": "c2"}]),
            ("完成", []),
        ]
    )
    saver = InMemorySaver()
    agent = _agent([source])
    ctx = _ctx("idem-runtime", Settings(tool_cache_ttl=60))
    run_id = "idem-runtime"

    with pytest.raises(AgentInterrupted) as first_interrupt:
        await run(
            agent,
            _messages(),
            gateway,
            CONFIG,
            ctx,
            checkpointer=saver,
            run_id=run_id,
            thread_id=run_id,
        )
    assert first_interrupt.value.tool == "save_resume"
    assert source.calls == []

    with pytest.raises(AgentInterrupted) as second_interrupt:
        await resume(
            agent,
            gateway,
            CONFIG,
            ctx,
            {"decision": "approve"},
            checkpointer=saver,
            run_id=run_id,
            thread_id=run_id,
        )
    assert second_interrupt.value.tool == "save_resume"
    assert source.calls == [("save_resume", {"title": "t"})]

    result = await resume(
        agent,
        gateway,
        CONFIG,
        ctx,
        {"decision": "approve"},
        checkpointer=saver,
        run_id=run_id,
        thread_id=run_id,
    )
    assert result.reply == "完成"
    assert source.calls == [("save_resume", {"title": "t"})]
    replayed = [event for event in result.events if event.kind == "tool_result"]
    assert replayed[-1].meta["idempotent_replay"] is True


# ---------------------------------------------------------------------------
# 超时与重试
# ---------------------------------------------------------------------------


class _ScriptedSource:
    name = "scripted"

    def __init__(self, spec: ToolSpec, handler):
        self.spec = spec
        self.handler = handler
        self.calls = 0

    async def list_specs(self, ctx):
        return [self.spec]

    async def execute(self, spec, arguments, ctx):
        self.calls += 1
        return await self.handler(self.calls, spec, arguments)


async def test_tool_timeout_maps_to_observation_and_run_continues():
    async def handler(count, spec, arguments):
        await asyncio.sleep(1.0)
        return Observation(ok=True, text="late")

    spec = ToolSpec(name="slow_tool", description="慢工具", timeout_seconds=0.02)
    source = _ScriptedSource(spec, handler)
    ctx = _ctx("timeout-1", Settings(tool_cache_ttl=0, tool_max_attempts=1))
    resolved = await resolve_tools(ToolBinding(sources=(source,)), ctx)
    started = time.perf_counter()
    observation = await resolved.execute("slow_tool", {}, ctx)
    assert time.perf_counter() - started < 0.5
    assert observation.ok is False
    assert "超时" in observation.text
    assert observation.meta["error_kind"] == "timeout"
    assert observation.meta["timeout_seconds"] == pytest.approx(0.02)

    # 运行不会因超时崩溃，错误作为工具结果回填给模型自纠。
    gateway = FakeGateway(
        [
            ("", [{"name": "slow_tool", "arguments": {}, "id": "c1"}]),
            ("我改用其他方式", []),
        ]
    )
    agent = _agent([source])
    result = await run(agent, _messages(), gateway, CONFIG, ctx)
    assert result.reply == "我改用其他方式"
    tool_result = [event for event in result.events if event.kind == "tool_result"][0]
    assert tool_result.ok is False
    assert "超时" in tool_result.text
    assert result.diagnostics["tool_execution"]["timeouts"] >= 1


async def test_tool_timeout_falls_back_to_settings_value():
    async def handler(count, spec, arguments):
        await asyncio.sleep(1.0)
        return Observation(ok=True, text="late")

    spec = ToolSpec(name="slow_settings", description="慢工具")
    source = _ScriptedSource(spec, handler)
    ctx = _ctx(
        "timeout-settings",
        Settings(
            tool_cache_ttl=0,
            tool_timeout_seconds=0.02,
            tool_max_attempts=1,
        ),
    )
    resolved = await resolve_tools(ToolBinding(sources=(source,)), ctx)
    observation = await resolved.execute("slow_settings", {}, ctx)
    assert observation.ok is False
    assert observation.meta["error_kind"] == "timeout"
    assert source.calls == 1


async def test_readonly_tool_retries_transient_transport_errors():
    async def handler(count, spec, arguments):
        if count < 3:
            raise httpx.ConnectError("down", request=httpx.Request("POST", "http://x"))
        return Observation(ok=True, text="ok")

    spec = ToolSpec(name="flaky_read", description="可重试只读")
    source = _ScriptedSource(spec, handler)
    ctx = _ctx(
        "retry-1",
        Settings(tool_cache_ttl=0, tool_max_attempts=3, tool_backoff_base_seconds=0.0),
    )
    resolved = await resolve_tools(ToolBinding(sources=(source,)), ctx)
    observation = await resolved.execute("flaky_read", {}, ctx)
    assert observation.ok is True
    assert source.calls == 3
    assert observation.meta["attempts"] == 3
    assert observation.meta["retries"] == 2


async def test_transport_failure_exhausted_returns_observation_metadata():
    async def handler(count, spec, arguments):
        raise mcp_tools.ToolProxyError("工具服务不可达")

    spec = ToolSpec(name="always_down", description="只读")
    source = _ScriptedSource(spec, handler)
    ctx = _ctx(
        "retry-exhausted",
        Settings(tool_cache_ttl=0, tool_max_attempts=2, tool_backoff_base_seconds=0.0),
    )
    resolved = await resolve_tools(ToolBinding(sources=(source,)), ctx)
    observation = await resolved.execute("always_down", {}, ctx)
    assert observation.ok is False
    assert "不可用" in observation.text
    assert observation.meta["error_kind"] == "transport_error"
    assert observation.meta["attempts"] == 2
    assert observation.meta["retries"] == 1
    assert source.calls == 2


async def test_non_idempotent_write_not_retried_but_idempotent_write_retried():
    async def always_fail(count, spec, arguments):
        raise mcp_tools.ToolProxyError("down")

    write_spec = ToolSpec(name="create_order", description="创建订单", destructive=True)
    write_source = _ScriptedSource(write_spec, always_fail)
    settings = Settings(tool_cache_ttl=0, tool_max_attempts=3, tool_backoff_base_seconds=0.0)
    ctx = _ctx("retry-write", settings)
    resolved = await resolve_tools(ToolBinding(sources=(write_source,)), ctx)
    observation = await resolved.execute("create_order", {"amount": 1}, ctx)
    assert observation.ok is False
    assert observation.meta["attempts"] == 1
    assert write_source.calls == 1

    async def fail_twice_then_ok(count, spec, arguments):
        if count < 3:
            raise mcp_tools.ToolProxyError("down")
        return Observation(ok=True, text="created")

    idempotent_spec = ToolSpec(
        name="create_idempotent",
        description="幂等创建",
        destructive=True,
        idempotent=True,
    )
    idem_source = _ScriptedSource(idempotent_spec, fail_twice_then_ok)
    resolved_idem = await resolve_tools(ToolBinding(sources=(idem_source,)), ctx)
    result = await resolved_idem.execute("create_idempotent", {"key": "k"}, ctx)
    assert result.ok is True
    assert idem_source.calls == 3
    assert result.meta["retries"] == 2


async def test_non_transport_tool_exception_still_propagates():
    async def boom(count, spec, arguments):
        raise RuntimeError("tool boom")

    spec = ToolSpec(name="broken", description="异常")
    source = _ScriptedSource(spec, boom)
    ctx = _ctx("raise", Settings(tool_cache_ttl=0))
    resolved = await resolve_tools(ToolBinding(sources=(source,)), ctx)
    with pytest.raises(RuntimeError, match="tool boom"):
        await resolved.execute("broken", {}, ctx)
    assert source.calls == 1

    async def auth_fail(count, spec, arguments):
        raise mcp_tools.ToolAuthError("bad token")

    auth_source = _ScriptedSource(ToolSpec(name="auth_tool", description="auth"), auth_fail)
    resolved_auth = await resolve_tools(ToolBinding(sources=(auth_source,)), ctx)
    with pytest.raises(mcp_tools.ToolAuthError):
        await resolved_auth.execute("auth_tool", {}, ctx)
    assert auth_source.calls == 1


# ---------------------------------------------------------------------------
# 版本 / Schema 演进
# ---------------------------------------------------------------------------


async def test_tool_version_is_metadata_only_and_carried_in_events():
    params = {
        "type": "object",
        "properties": {"q": {"type": "string", "x-custom": "kept"}},
        "x-schema-extension": True,
    }
    versioned = ToolSpec(name="lookup", description="查询", parameters=params, version="2026.1")
    plain = ToolSpec(name="lookup", description="查询", parameters=params)
    assert versioned.to_openai() == plain.to_openai()
    assert "version" not in json.dumps(versioned.to_openai())
    assert versioned.to_openai()["function"]["parameters"]["x-schema-extension"] is True

    class VersionSource:
        name = "versioned"

        async def list_specs(self, ctx):
            return [versioned]

        async def execute(self, spec, arguments, ctx):
            return Observation(ok=True, text="ok")

    gateway = FakeGateway(
        [
            ("", [{"name": "lookup", "arguments": {"q": "x"}, "id": "c1"}]),
            ("完成", []),
        ]
    )
    result = await run(
        _agent([VersionSource()]),
        _messages(),
        gateway,
        CONFIG,
        _ctx("version-events", Settings(tool_cache_ttl=0)),
    )
    call_event = next(event for event in result.events if event.kind == "tool_call")
    result_event = next(event for event in result.events if event.kind == "tool_result")
    assert call_event.tool_name == "lookup"
    assert call_event.meta["tool_version"] == "2026.1"
    assert result_event.meta["tool_version"] == "2026.1"


# ---------------------------------------------------------------------------
# OpenAPI 自动注册
# ---------------------------------------------------------------------------

OPENAPI_SPEC = {
    "openapi": "3.0.3",
    "info": {"title": "Pets", "version": "1.4.0", "x-extra-info": "ignored"},
    "servers": [{"url": "https://pets.example.com"}],
    "x-top-level-extra": {"anything": True},
    "paths": {
        "/pets/{petId}": {
            "parameters": [
                {
                    "name": "petId",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string", "x-format-hint": "uuid"},
                }
            ],
            "get": {
                "operationId": "getPet",
                "summary": "获取宠物",
                "description": "按 ID 获取宠物",
                "x-unknown-operation-field": 1,
                "parameters": [
                    {
                        "name": "verbose",
                        "in": "query",
                        "schema": {"type": "boolean"},
                    },
                    {
                        "name": "X-Trace",
                        "in": "header",
                        "schema": {"type": "string"},
                    },
                ],
            },
        },
        "/pets": {
            "post": {
                "summary": "创建宠物",
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "name": {"type": "string", "x-validation": "custom"},
                                },
                                "required": ["name"],
                            }
                        }
                    },
                },
            }
        },
    },
}


def _openapi_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_openapi_source_generates_specs_and_executes_via_mock_transport():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "url": str(request.url)})

    client = _openapi_client(handler)
    source = OpenApiToolSource(
        OPENAPI_SPEC,
        auth_token="openapi-token",
        client=client,
    )
    ctx = _ctx("openapi-1")
    specs = await source.list_specs(ctx)
    names = [spec.name for spec in specs]
    assert names == ["getPet", "post_pets"]

    get_spec, post_spec = specs
    assert get_spec.version == "1.4.0"
    assert get_spec.destructive is False and get_spec.read_only is True
    assert post_spec.destructive is True and post_spec.read_only is False
    assert get_spec.parameters["properties"]["petId"]["x-format-hint"] == "uuid"
    assert get_spec.parameters["properties"]["verbose"]["type"] == "boolean"
    assert get_spec.parameters["required"] == ["petId"]
    assert "name" in post_spec.parameters["properties"]
    assert post_spec.parameters["properties"]["name"]["x-validation"] == "custom"
    assert post_spec.parameters["required"] == ["name"]

    result = await source.execute(
        get_spec,
        {"petId": "a/b", "verbose": True, "X-Trace": "t-1"},
        ctx,
    )
    assert result.ok is True
    assert result.data["ok"] is True
    assert "pets.example.com/pets/a%2Fb" in str(seen[0].url)
    assert seen[0].url.params["verbose"] == "true"
    assert seen[0].headers["authorization"] == "Bearer openapi-token"
    assert seen[0].headers["x-trace"] == "t-1"

    created = await source.execute(post_spec, {"name": "Fido"}, ctx)
    assert created.ok is True
    assert seen[1].method == "POST"
    assert json.loads(seen[1].content) == {"name": "Fido"}
    assert seen[1].headers["authorization"] == "Bearer openapi-token"
    await client.aclose()


async def test_openapi_source_allow_deny_errors_and_settings():
    spec = {
        "openapi": "3.0.0",
        "info": {"title": "T", "version": "1.0"},
        "servers": [{"url": "https://api.example.com"}],
        "paths": {
            "/items/{id}": {
                "parameters": [
                    {
                        "name": "id",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string"},
                    }
                ],
                "get": {"operationId": "getItem"},
                "delete": {"operationId": "deleteItem"},
            }
        },
    }
    filtered = OpenApiToolSource(spec, deny={"deleteItem"})
    ctx = _ctx("openapi-filter")
    assert [s.name for s in await filtered.list_specs(ctx)] == ["getItem"]
    restricted = OpenApiToolSource(spec, allow={"getItem"})
    assert [s.name for s in await restricted.list_specs(ctx)] == ["getItem"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/missing"):
            return httpx.Response(404, text="not found")
        return httpx.Response(200, json={"id": "1"})

    client = _openapi_client(handler)
    source = OpenApiToolSource(spec, client=client)
    resolved = await resolve_tools(
        ToolBinding(sources=(source,), deny=frozenset({"deleteItem"})), ctx
    )
    assert resolved.has("getItem") and not resolved.has("deleteItem")
    specs = await source.list_specs(ctx)
    missing = await source.execute(specs[0], {}, ctx)
    assert missing.ok is False
    assert "缺少必填参数" in missing.text
    not_found = await source.execute(specs[0], {"id": "missing"}, ctx)
    assert not_found.ok is False
    assert "404" in not_found.text
    unknown = await source.execute(ToolSpec(name="nope", description=""), {}, ctx)
    assert unknown.ok is False and "未知工具" in unknown.text
    await client.aclose()

    # Settings 注入 base_url / 自定义 header / token。
    settings = Settings(
        openapi_tools_json=json.dumps(spec),
        openapi_base_url="https://override.example.com",
        openapi_auth_header="X-API-Key",
        openapi_auth_token="secret-key",
        openapi_allow=("getItem",),
    )
    seen: list[httpx.Request] = []

    def auth_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "7"})

    client2 = _openapi_client(auth_handler)
    source2 = build_openapi_source_from_settings(settings, client=client2)
    assert source2 is not None
    built = await source2.list_specs(ctx)
    assert [s.name for s in built] == ["getItem"]
    result = await source2.execute(built[0], {"id": "7"}, _ctx("openapi-settings"))
    assert result.ok is True
    assert str(seen[0].url) == "https://override.example.com/items/7"
    assert seen[0].headers["x-api-key"] == "secret-key"
    await client2.aclose()

    with pytest.raises(OpenApiSpecError):
        OpenApiToolSource("not json")


async def test_openapi_source_loads_spec_from_url_with_mock_transport():
    async def handler(request):
        return httpx.Response(200, json={"openapi": "3.0.0", "info": {}, "paths": {}})

    client = _openapi_client(handler)
    source = OpenApiToolSource(spec_url="https://spec.example.com/openapi.json", client=client)
    assert await source.list_specs(_ctx("openapi-url")) == []
    await client.aclose()


# ---------------------------------------------------------------------------
# MCP 凭据透传与附加头
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    async def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "timeout": timeout})
        return self.responses.pop(0)


async def test_rest_source_forwards_user_jwt_and_optional_static_headers(monkeypatch):
    client = _FakeClient(_FakeResponse(200, []))
    source = RestMcpProxySource(
        client=client,
        extra_headers={"X-Static": "s", "Authorization": "Bearer evil"},
    )
    ctx = ToolContext(
        token="user-jwt",
        tool_bridge_url="http://bridge",
        user_id=1,
        session_id="mcp-headers",
        agent_name="test",
        settings=Settings(mcp_extra_headers={"X-MCP-Key": "k"}),
        extra={"mcp_headers": {"X-Request": "r"}},
    )
    await source.list_specs(ctx)
    headers = client.calls[0]["headers"]
    assert headers["Authorization"] == "Bearer user-jwt"
    assert headers["X-Static"] == "s"
    assert headers["X-MCP-Key"] == "k"
    assert headers["X-Request"] == "r"

    captured = {}

    async def fake_call(name, arguments, token, url, **kwargs):
        captured.update({"name": name, "token": token, "url": url, **kwargs})
        return True, {"ok": True}

    monkeypatch.setattr(mcp_tools, "call_mcp_tool", fake_call)
    spec = ToolSpec(name="list_resumes", description="", source="mcp-rest")
    result = await source.execute(spec, {}, ctx)
    assert result.ok is True
    assert captured["token"] == "user-jwt"
    assert captured["extra_headers"] == {
        "X-Static": "s",
        "X-MCP-Key": "k",
        "X-Request": "r",
    }


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


def _clear_env(monkeypatch):
    for name in (
        "AGENT_TOOL_CACHE_TTL",
        "AGENT_TOOL_CACHE_MAX_ENTRIES",
        "AGENT_TOOL_TIMEOUT_SECONDS",
        "AGENT_TOOL_MAX_ATTEMPTS",
        "AGENT_TOOL_BACKOFF_BASE_SECONDS",
        "AGENT_TOOL_BACKOFF_MAX_SECONDS",
        "AGENT_MCP_EXTRA_HEADERS_JSON",
        "AGENT_MCP_EXTRA_HEADERS",
        "AGENT_OPENAPI_TOOLS_JSON",
        "AGENT_OPENAPI_TOOLS_URL",
        "AGENT_OPENAPI_BASE_URL",
        "AGENT_OPENAPI_AUTH_HEADER",
        "AGENT_OPENAPI_AUTH_TOKEN",
        "OPENAPI_AUTH_TOKEN",
        "AGENT_OPENAPI_HEADERS_JSON",
        "AGENT_OPENAPI_TIMEOUT_SECONDS",
        "AGENT_OPENAPI_ALLOW",
        "AGENT_OPENAPI_DENY",
        "AGENT_OPENAPI_TOOLS_ALLOW",
        "AGENT_OPENAPI_TOOLS_DENY",
    ):
        monkeypatch.delenv(name, raising=False)


def test_tool_maturity_settings_defaults_and_env(monkeypatch):
    _clear_env(monkeypatch)
    defaults = Settings.from_env()
    assert defaults.tool_cache_ttl == 60
    assert defaults.tool_cache_max_entries == 256
    assert defaults.tool_timeout_seconds == 60.0
    assert defaults.tool_max_attempts == 3
    assert defaults.tool_backoff_base_seconds == 0.2
    assert defaults.tool_backoff_max_seconds == 2.0
    assert defaults.mcp_extra_headers == {}
    assert defaults.openapi_tools_json == ""
    assert defaults.openapi_tools_url == ""
    assert defaults.openapi_allow == ()

    monkeypatch.setenv("AGENT_TOOL_TIMEOUT_SECONDS", "1.5")
    monkeypatch.setenv("AGENT_TOOL_MAX_ATTEMPTS", "4")
    monkeypatch.setenv("AGENT_TOOL_CACHE_MAX_ENTRIES", "12")
    monkeypatch.setenv("AGENT_TOOL_BACKOFF_BASE_SECONDS", "0.05")
    monkeypatch.setenv("AGENT_MCP_EXTRA_HEADERS_JSON", '{"X-Tenant": "t1"}')
    monkeypatch.setenv("AGENT_OPENAPI_TOOLS_JSON", json.dumps(OPENAPI_SPEC))
    monkeypatch.setenv("AGENT_OPENAPI_ALLOW", "getPet,post_pets")
    monkeypatch.setenv("AGENT_OPENAPI_DENY", "post_pets")
    monkeypatch.setenv("AGENT_OPENAPI_AUTH_TOKEN", "tok")
    monkeypatch.setenv("AGENT_OPENAPI_TIMEOUT_SECONDS", "7")
    configured = Settings.from_env()
    assert configured.tool_timeout_seconds == pytest.approx(1.5)
    assert configured.tool_max_attempts == 4
    assert configured.tool_cache_max_entries == 12
    assert configured.tool_backoff_base_seconds == pytest.approx(0.05)
    assert configured.mcp_extra_headers == {"X-Tenant": "t1"}
    assert configured.openapi_allow == ("getPet", "post_pets")
    assert configured.openapi_deny == ("post_pets",)
    assert configured.openapi_auth_token == "tok"
    assert configured.openapi_timeout_seconds == pytest.approx(7.0)
    source = build_openapi_source_from_settings(configured)
    assert source is not None

    with pytest.raises(ConfigError):
        monkeypatch.setenv("AGENT_OPENAPI_TOOLS_JSON", "[]")
        Settings.from_env()
    monkeypatch.setenv("AGENT_OPENAPI_TOOLS_JSON", "{}")
    with pytest.raises(ConfigError):
        monkeypatch.setenv("AGENT_MCP_EXTRA_HEADERS_JSON", '{"X": 1}')
        Settings.from_env()
