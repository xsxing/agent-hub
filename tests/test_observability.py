"""可观测性（Tracing / Metrics）与成本看板 API 测试。"""

from __future__ import annotations

import datetime as dt
import re

import httpx
import pytest
from agent_runtime import app as app_module
from agent_runtime.framework.agent import _accumulate_message, run
from agent_runtime.framework.config import ConfigError, Settings
from agent_runtime.framework.llm import (
    LLMConfig,
    LLMGatewayError,
    LLMResponse,
)
from agent_runtime.framework.llm_adapter import ai_message_from_response
from agent_runtime.framework.models import (
    AgentSpec,
    Observation,
    ToolBinding,
    ToolResultEvent,
    ToolSpec,
    Usage,
)
from agent_runtime.framework.orchestration import _add_usage
from agent_runtime.framework.resilience import ResilientGateway
from agent_runtime.framework.tools import RestMcpProxySource, StaticToolSource, ToolContext
from agent_runtime.framework.workspace import SandboxToolSource
from agent_runtime.models import AgentApproval, AgentEvent, AgentRun, ChatSession
from agent_runtime.observability import (
    init_tracing,
    inject_trace_headers,
    record_approval,
    record_llm_call,
    record_run,
    record_tokens,
    record_tool_call,
    shutdown_tracing,
    span,
)
from agent_runtime.quota import record_usage, set_price
from agent_runtime.workspaces.service import ensure_default_workspace
from asgi_lifespan import LifespanManager
from langchain_core.messages import AIMessage
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import REGISTRY

from tests.asgi_utils import async_client
from tests.conftest import login, register
from tests.fakes import FakeGateway


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def test_observability_settings_defaults_and_env(monkeypatch):
    for name in (
        "AGENT_OTEL_ENABLED",
        "AGENT_OTEL_SERVICE_NAME",
        "AGENT_OTEL_EXPORTER_OTLP_ENDPOINT",
        "AGENT_METRICS_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    defaults = Settings.from_env()
    assert defaults.otel_enabled is False
    assert defaults.otel_service_name == "agent-runtime"
    assert defaults.otel_exporter_otlp_endpoint == ""
    assert defaults.metrics_enabled is True

    monkeypatch.setenv("AGENT_OTEL_ENABLED", "true")
    monkeypatch.setenv("AGENT_OTEL_SERVICE_NAME", "agent-runtime-test")
    monkeypatch.setenv("AGENT_OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    monkeypatch.setenv("AGENT_METRICS_ENABLED", "false")
    settings = Settings.from_env()
    assert settings.otel_enabled is True
    assert settings.otel_service_name == "agent-runtime-test"
    assert settings.otel_exporter_otlp_endpoint == "http://collector:4318"
    assert settings.metrics_enabled is False

    monkeypatch.setenv("AGENT_OTEL_ENABLED", "maybe")
    with pytest.raises(ConfigError):
        Settings.from_env()

    monkeypatch.setenv("AGENT_OTEL_ENABLED", "false")
    monkeypatch.setenv("AGENT_OTEL_EXPORTER_OTLP_ENDPOINT", "not-a-url")
    with pytest.raises(ConfigError):
        Settings.from_env()


# ---------------------------------------------------------------------------
# Prometheus metrics
# ---------------------------------------------------------------------------


def _sample(name: str, labels: dict[str, str] | None = None) -> float:
    value = REGISTRY.get_sample_value(name, labels or {})
    return 0.0 if value is None else float(value)


def test_metrics_helpers_record_expected_series():
    agent = "obs-unit-agent"
    provider = "obs-provider"
    model = "obs-model"
    tool = "obs-tool"

    before_runs = _sample("agent_runs_total", {"agent": agent, "stop_reason": "completed"})
    before_run_count = _sample("agent_run_duration_seconds_count", {"agent": agent})
    before_run_sum = _sample("agent_run_duration_seconds_sum", {"agent": agent})
    record_run(agent, "completed", 1.5)
    assert (
        _sample("agent_runs_total", {"agent": agent, "stop_reason": "completed"}) == before_runs + 1
    )
    assert _sample("agent_run_duration_seconds_count", {"agent": agent}) == (before_run_count + 1)
    assert _sample("agent_run_duration_seconds_sum", {"agent": agent}) > before_run_sum

    before_llm = _sample(
        "llm_calls_total",
        {"provider": provider, "model": model, "outcome": "ok"},
    )
    record_llm_call(
        provider,
        model,
        outcome="ok",
        duration_seconds=0.25,
        retries=2,
        fallbacks=1,
    )
    assert (
        _sample(
            "llm_calls_total",
            {"provider": provider, "model": model, "outcome": "ok"},
        )
        == before_llm + 1
    )
    assert _sample("llm_call_duration_seconds_count", {"provider": provider, "model": model}) >= 1
    assert _sample("llm_retries_total", {"provider": provider, "model": model}) == 2
    assert _sample("llm_fallbacks_total", {"provider": provider, "model": model}) == 1

    record_tool_call(tool, ok=True, duration_seconds=0.1)
    record_tool_call(tool, ok=False, duration_seconds=0.2)
    assert _sample("tool_calls_total", {"tool": tool, "ok": "true"}) == 1
    assert _sample("tool_calls_total", {"tool": tool, "ok": "false"}) == 1
    assert _sample("tool_call_duration_seconds_count", {"tool": tool}) == 2

    before_approve = _sample("approvals_total", {"decision": "approve"})
    record_approval("approve")
    assert _sample("approvals_total", {"decision": "approve"}) == before_approve + 1

    record_tokens(
        provider,
        model,
        prompt_tokens=10,
        completion_tokens=4,
        cached_tokens=2,
    )
    assert _sample("tokens_total", {"provider": provider, "model": model, "kind": "prompt"}) == 10
    assert (
        _sample("tokens_total", {"provider": provider, "model": model, "kind": "completion"}) == 4
    )
    assert _sample("tokens_total", {"provider": provider, "model": model, "kind": "cached"}) == 2


def test_metrics_helpers_respect_enabled_false():
    agent = "obs-disabled-agent"
    before = _sample("agent_runs_total", {"agent": agent, "stop_reason": "completed"})
    record_run(agent, "completed", 1.0, enabled=False)
    record_llm_call(
        "obs-provider",
        "obs-disabled-model",
        outcome="ok",
        duration_seconds=1.0,
        enabled=False,
    )
    record_tool_call("obs-disabled-tool", ok=True, duration_seconds=1.0, enabled=False)
    record_approval("reject", enabled=False)
    record_tokens("obs-provider", "obs-disabled-model", prompt_tokens=99, enabled=False)
    assert _sample("agent_runs_total", {"agent": agent, "stop_reason": "completed"}) == before
    assert (
        _sample(
            "llm_calls_total",
            {"provider": "obs-provider", "model": "obs-disabled-model", "outcome": "ok"},
        )
        == 0.0
    )


# ---------------------------------------------------------------------------
# Tracing helpers
# ---------------------------------------------------------------------------


class _TracingContext:
    def __init__(self) -> None:
        self.exporter = InMemorySpanExporter()
        self.settings = Settings(
            otel_enabled=True,
            otel_service_name="agent-runtime-test",
        )
        init_tracing(self.settings, exporter=self.exporter)

    def close(self) -> list:
        spans = list(self.exporter.get_finished_spans())
        shutdown_tracing()
        return spans


async def test_otel_spans_present_with_attributes_and_no_sensitive_data():
    context = _TracingContext()
    try:

        async def execute(spec, args, ctx):
            return Observation(ok=True, text="pong")

        tool_source = StaticToolSource(
            "static",
            [ToolSpec(name="echo", description="echo")],
            execute,
        )
        gateway = FakeGateway(
            [
                LLMResponse(
                    content="",
                    tool_calls=[
                        {
                            "name": "echo",
                            "arguments": {"secret_argument": "TOOL_ARG_SECRET"},
                            "id": "c1",
                        }
                    ],
                    usage={"prompt_tokens": 10, "completion_tokens": 5},
                    model="m1",
                    latency_ms=12.0,
                ),
                LLMResponse(
                    content="final answer",
                    usage={"prompt_tokens": 7, "completion_tokens": 3},
                    model="m1",
                    latency_ms=8.0,
                    attempts=2,
                    fallback_index=1,
                ),
            ]
        )
        agent = AgentSpec(
            name="obs-span-agent",
            title="观测测试",
            system_prompt="你是观测测试",
            tools=ToolBinding(sources=(tool_source,)),
        )
        config = LLMConfig(
            provider="deepseek",
            base_url="https://api.deepseek.com",
            api_key="sk-secret-key",
            model="m1",
            fallback_models=("m2",),
        )
        ctx = ToolContext(
            token="user-token-secret",
            tool_bridge_url="http://client",
            user_id=42,
            session_id="s-spans",
            agent_name="obs-span-agent",
            settings=context.settings,
            extra={"context_influenced": True},
        )
        messages = [
            {"role": "system", "content": "system prompt secret"},
            {"role": "user", "content": "USER_MESSAGE_SECRET"},
        ]
        result = await run(
            agent,
            messages,
            gateway,
            config,
            ctx,
            run_id="r-spans",
        )
        assert result.stop_reason == "completed"
        assert result.metrics.llm_retries == 1
        assert result.metrics.llm_fallbacks == 1
        assert result.metrics.model_usage["m1"]["retries"] == 1
        assert result.metrics.model_usage["m1"]["fallbacks"] == 1

        spans = context.close()
    finally:
        shutdown_tracing()

    by_name: dict[str, list] = {}
    for finished in spans:
        by_name.setdefault(finished.name, []).append(finished)
    assert "agent.run" in by_name
    assert len(by_name.get("llm.call", [])) == 2
    assert len(by_name.get("tool.execute", [])) == 1

    run_span = by_name["agent.run"][0]
    attrs = dict(run_span.attributes or {})
    assert attrs["agent"] == "obs-span-agent"
    assert attrs["agent.name"] == "obs-span-agent"
    assert attrs["run_id"] == "r-spans"
    assert attrs["session_id"] == "s-spans"
    assert attrs["model"] == "m1"
    assert attrs["user_id"] == 42
    assert attrs["stop_reason"] == "completed"
    assert attrs["llm_calls"] == 2
    assert attrs["tokens"] == 25
    assert attrs["duration_ms"] >= 0

    llm_span = by_name["llm.call"][1]
    llm_attrs = dict(llm_span.attributes or {})
    assert llm_attrs["provider"] == "deepseek"
    assert llm_attrs["model"] == "m1"
    assert llm_attrs["attempts"] == 2
    assert llm_attrs["fallback_index"] == 1
    assert llm_attrs["stream"] is False
    assert llm_attrs["prompt_tokens"] == 7
    assert llm_attrs["completion_tokens"] == 3
    assert llm_attrs["duration_ms"] >= 0

    tool_span = by_name["tool.execute"][0]
    tool_attrs = dict(tool_span.attributes or {})
    assert tool_attrs["tool"] == "echo"
    assert tool_attrs["ok"] is True
    assert tool_attrs["blocked"] is False
    assert tool_attrs["approval_required"] is False
    assert tool_attrs["duration_ms"] >= 0

    for finished in spans:
        for key, value in (finished.attributes or {}).items():
            lowered = key.lower()
            assert lowered not in {
                "content",
                "message",
                "messages",
                "arguments",
                "args",
                "api_key",
                "authorization",
                "token",
            }
            assert "TOOL_ARG_SECRET" not in str(value)
            assert "USER_MESSAGE_SECRET" not in str(value)
            assert "system prompt secret" not in str(value)
            assert "sk-secret-key" not in str(value)
            assert "user-token-secret" not in str(value)


async def test_tracing_disabled_is_safe_noop():
    shutdown_tracing()
    exporter = InMemorySpanExporter()
    settings = Settings(otel_enabled=False)
    init_tracing(settings, exporter=exporter)
    # 未启用时忽略注入的 exporter，保持 no-op。
    headers: dict[str, str] = {"X-Test": "1"}
    with span("noop.span", foo="bar") as handle:
        handle.set_attribute("ok", True)
        assert inject_trace_headers(headers) is headers
        assert "traceparent" not in headers

    gateway = FakeGateway([LLMResponse(content="ok", model="m1")])
    agent = AgentSpec(name="obs-noop", title="noop", system_prompt="p")
    config = LLMConfig(provider="deepseek", base_url="https://x", api_key="k", model="m1")
    ctx = ToolContext(
        token="t",
        tool_bridge_url="http://client",
        user_id=1,
        session_id="s",
        agent_name="obs-noop",
        settings=Settings(metrics_enabled=False),
    )
    result = await run(
        agent,
        [{"role": "user", "content": "hi"}],
        gateway,
        config,
        ctx,
    )
    assert result.stop_reason == "completed"
    assert exporter.get_finished_spans() == ()
    shutdown_tracing()


def test_inject_trace_headers_inside_span():
    context = _TracingContext()
    try:
        with span("parent.span"):
            headers: dict[str, str] = {}
            inject_trace_headers(headers)
        assert re.match(r"^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$", headers["traceparent"])
    finally:
        spans = context.close()
    assert [item.name for item in spans] == ["parent.span"]


async def test_sandbox_request_span_and_traceparent_propagation():
    context = _TracingContext()
    received: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        received.update(dict(request.headers))
        return httpx.Response(200, json={"ok": True, "text": "done"})

    try:
        settings = Settings(
            otel_enabled=True,
            workspace_sandbox_url="http://sandbox:8000",
            workspace_sandbox_token="internal-token",
        )
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        source = SandboxToolSource(settings, client=client)
        try:
            with span("parent.span"):
                observation = await source._post("terminal", {"arguments": {"command": "echo"}})
        finally:
            await client.aclose()
        assert observation.ok is True
        spans = context.close()
    finally:
        shutdown_tracing()

    assert received.get("traceparent")
    assert re.match(r"^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$", received["traceparent"])
    sandbox_spans = [item for item in spans if item.name == "sandbox.request"]
    assert len(sandbox_spans) == 1
    attrs = dict(sandbox_spans[0].attributes or {})
    assert attrs["method"] == "POST"
    assert attrs["path"] == "/v1/tools/terminal"
    assert attrs["status_code"] == 200


# ---------------------------------------------------------------------------
# Metrics + spans from framework runs
# ---------------------------------------------------------------------------


class _MetricsRunContext:
    agent = "obs-metrics-run"
    provider = "obs-metrics-provider"
    model = "obs-metrics-model"


async def test_framework_run_increments_metrics_and_exposes_endpoint(agent_client):
    labels_agent = _MetricsRunContext.agent
    provider = _MetricsRunContext.provider
    model = _MetricsRunContext.model

    async def execute(spec, args, ctx):
        return Observation(ok=True, text="ok")

    source = StaticToolSource(
        "static",
        [ToolSpec(name="obs_metric_tool", description="metric tool")],
        execute,
    )
    gateway = FakeGateway(
        [
            LLMResponse(
                content="",
                tool_calls=[{"name": "obs_metric_tool", "arguments": {}, "id": "c1"}],
                usage={"prompt_tokens": 11, "completion_tokens": 2, "cache_hit_tokens": 1},
                model=model,
            ),
            LLMResponse(
                content="完成",
                usage={"prompt_tokens": 5, "completion_tokens": 3},
                model=model,
            ),
        ]
    )
    before_run = _sample(
        "agent_runs_total",
        {"agent": labels_agent, "stop_reason": "completed"},
    )
    before_llm = _sample(
        "llm_calls_total",
        {"provider": provider, "model": model, "outcome": "ok"},
    )
    before_tool = _sample("tool_calls_total", {"tool": "obs_metric_tool", "ok": "true"})
    before_prompt = _sample(
        "tokens_total", {"provider": provider, "model": model, "kind": "prompt"}
    )
    before_completion = _sample(
        "tokens_total", {"provider": provider, "model": model, "kind": "completion"}
    )
    before_cached = _sample(
        "tokens_total", {"provider": provider, "model": model, "kind": "cached"}
    )

    agent = AgentSpec(
        name=labels_agent,
        title="指标测试",
        system_prompt="你是测试",
        tools=ToolBinding(sources=(source,)),
    )
    config = LLMConfig(
        provider=provider,
        base_url="https://example.test",
        api_key="k",
        model=model,
    )
    ctx = ToolContext(
        token="t",
        tool_bridge_url="http://client",
        user_id=1,
        session_id="s-metrics",
        agent_name=labels_agent,
        settings=Settings(),
        extra={"context_influenced": True},
    )
    result = await run(
        agent,
        [{"role": "user", "content": "hi"}],
        gateway,
        config,
        ctx,
    )
    assert result.stop_reason == "completed"
    assert (
        _sample(
            "agent_runs_total",
            {"agent": labels_agent, "stop_reason": "completed"},
        )
        == before_run + 1
    )
    assert (
        _sample(
            "llm_calls_total",
            {"provider": provider, "model": model, "outcome": "ok"},
        )
        == before_llm + 2
    )
    assert _sample("tool_calls_total", {"tool": "obs_metric_tool", "ok": "true"}) == before_tool + 1
    assert (
        _sample("tokens_total", {"provider": provider, "model": model, "kind": "prompt"})
        == before_prompt + 16
    )
    assert (
        _sample(
            "tokens_total",
            {"provider": provider, "model": model, "kind": "completion"},
        )
        == before_completion + 5
    )
    assert (
        _sample("tokens_total", {"provider": provider, "model": model, "kind": "cached"})
        == before_cached + 1
    )

    response = await agent_client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain; version=0.0.4")
    for name in (
        "agent_runs_total",
        "agent_run_duration_seconds",
        "llm_calls_total",
        "llm_call_duration_seconds",
        "llm_retries_total",
        "llm_fallbacks_total",
        "tool_calls_total",
        "tool_call_duration_seconds",
        "approvals_total",
        "tokens_total",
    ):
        assert name in response.text
    assert f'agent="{labels_agent}"' in response.text
    assert 'stop_reason="completed"' in response.text


async def test_framework_run_skips_metrics_when_disabled():
    agent = "obs-metrics-disabled-agent"
    before = _sample("agent_runs_total", {"agent": agent, "stop_reason": "completed"})
    gateway = FakeGateway([LLMResponse(content="ok", model="obs-disabled-model")])
    spec = AgentSpec(name=agent, title="disabled", system_prompt="p")
    config = LLMConfig(
        provider="obs-disabled-provider",
        base_url="https://x",
        api_key="k",
        model="obs-disabled-model",
    )
    ctx = ToolContext(
        token="t",
        tool_bridge_url="http://x",
        user_id=1,
        session_id="s",
        agent_name=agent,
        settings=Settings(metrics_enabled=False),
    )
    await run(spec, [{"role": "user", "content": "hi"}], gateway, config, ctx)
    assert _sample("agent_runs_total", {"agent": agent, "stop_reason": "completed"}) == before


# ---------------------------------------------------------------------------
# ResilientGateway retry/fallback metadata
# ---------------------------------------------------------------------------


def test_ai_message_includes_gateway_attempts_and_fallback_index():
    config = LLMConfig(
        provider="deepseek",
        base_url="https://api.deepseek.com",
        api_key="k",
        model="primary",
        fallback_models=("backup",),
    )
    response = LLMResponse(content="ok", model="backup", attempts=3, fallback_index=1)
    message = ai_message_from_response(response, config)
    assert message.response_metadata["gateway_attempts"] == 3
    assert message.response_metadata["gateway_fallback_index"] == 1
    assert "gateway_model" in message.response_metadata


def test_accumulate_message_tracks_retries_fallbacks_by_model():
    metrics: dict = {}
    _accumulate_message(
        metrics,
        AIMessage(
            content="",
            response_metadata={
                "gateway_model": "primary",
                "gateway_usage": {"prompt_tokens": 1},
                "gateway_attempts": 3,
                "gateway_fallback_index": 0,
            },
        ),
    )
    _accumulate_message(
        metrics,
        AIMessage(
            content="",
            response_metadata={
                "gateway_model": "backup",
                "gateway_usage": {"prompt_tokens": 2},
                "gateway_attempts": 1,
                "gateway_fallback_index": 1,
            },
        ),
    )
    assert metrics["llm_retries"] == 2
    assert metrics["llm_fallbacks"] == 1
    assert metrics["model_usage"]["primary"]["retries"] == 2
    assert "fallbacks" not in metrics["model_usage"]["primary"]
    assert metrics["model_usage"]["backup"]["fallbacks"] == 1


async def test_resilient_gateway_retry_and_fallback_metadata_reach_metrics():
    class FlakyPrimary:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def chat(self, messages, tools, config):
            self.calls.append(config.model)
            if config.model == "primary":
                if len(self.calls) == 1:
                    raise LLMGatewayError("api", "503", status_code=503)
                raise LLMGatewayError("api", "503", status_code=503)
            return LLMResponse(
                content="来自备用",
                model=config.model,
                usage={"prompt_tokens": 4, "completion_tokens": 2},
            )

        async def stream_chat(self, messages, tools, config):  # pragma: no cover
            raise NotImplementedError

    async def no_sleep(delay: float) -> None:
        return None

    agent = AgentSpec(name="obs-resilience", title="resilience", system_prompt="p")
    config = LLMConfig(
        provider="deepseek",
        base_url="https://x",
        api_key="k",
        model="primary",
        fallback_models=("backup",),
    )
    ctx = ToolContext(
        token="t",
        tool_bridge_url="http://x",
        user_id=1,
        session_id="s",
        agent_name="obs-resilience",
        settings=Settings(),
    )

    # fallback：主模型 1 次尝试耗尽后切到备用模型
    inner = FlakyPrimary()
    gateway = ResilientGateway(
        inner,
        timeout_s=1.0,
        max_attempts=1,
        backoff_base_s=0.0,
        backoff_max_s=0.0,
        fallback_enabled=True,
        sleep=no_sleep,
        rng=lambda: 0.0,
    )
    result = await run(
        agent,
        [{"role": "user", "content": "hi"}],
        gateway,
        config,
        ctx,
    )
    assert result.stop_reason == "completed"
    assert result.metrics.llm_fallbacks == 1
    assert result.metrics.model_usage["backup"]["fallbacks"] == 1
    assert inner.calls == ["primary", "backup"]

    # retry：主模型首次 503 后重试成功
    class RetryOnce:
        def __init__(self) -> None:
            self.calls = 0

        async def chat(self, messages, tools, config):
            self.calls += 1
            if self.calls == 1:
                raise LLMGatewayError("api", "503", status_code=503)
            return LLMResponse(
                content="重试成功",
                model=config.model,
                usage={"prompt_tokens": 3, "completion_tokens": 1},
            )

        async def stream_chat(self, messages, tools, config):  # pragma: no cover
            raise NotImplementedError

    retry_inner = RetryOnce()
    retry_gateway = ResilientGateway(
        retry_inner,
        timeout_s=1.0,
        max_attempts=2,
        backoff_base_s=0.0,
        backoff_max_s=0.0,
        fallback_enabled=False,
        sleep=no_sleep,
        rng=lambda: 0.0,
    )
    retry_result = await run(
        agent,
        [{"role": "user", "content": "hi"}],
        retry_gateway,
        config,
        ctx,
    )
    assert retry_result.metrics.llm_retries == 1
    assert retry_result.metrics.llm_fallbacks == 0
    assert retry_result.metrics.model_usage["primary"]["retries"] == 1


def test_usage_retry_fields_default_and_merge():
    empty = Usage()
    assert empty.llm_retries == 0
    assert empty.llm_fallbacks == 0
    loaded = Usage.model_validate({"prompt_tokens": 7})
    assert loaded.llm_retries == 0
    assert loaded.llm_fallbacks == 0

    combined = _add_usage(
        Usage(
            llm_retries=1,
            llm_fallbacks=1,
            model_usage={
                "backup": {
                    "prompt_tokens": 1,
                    "completion_tokens": 0,
                    "cached_tokens": 0,
                    "calls": 1,
                    "retries": 1,
                    "fallbacks": 1,
                }
            },
        ),
        Usage(llm_retries=2, llm_fallbacks=0),
    )
    assert combined.llm_retries == 3
    assert combined.llm_fallbacks == 1
    assert combined.model_usage["backup"]["retries"] == 1
    assert combined.model_usage["backup"]["fallbacks"] == 1


def test_tool_result_event_duration_optional_round_trip():
    event = ToolResultEvent(
        session_id="s",
        run_id="r",
        agent="chat",
        tool_name="echo",
        ok=True,
        text="ok",
        duration_ms=12.5,
    )
    assert event.duration_ms == 12.5
    legacy = ToolResultEvent(
        session_id="s",
        run_id="r",
        agent="chat",
        tool_name="echo",
        ok=False,
        text="bad",
    )
    assert legacy.duration_ms is None


# ---------------------------------------------------------------------------
# Admin observability / timeseries APIs
# ---------------------------------------------------------------------------


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setenv("AGENT_APPROVAL_TOKEN_KEY", "test-approval-key-0123456789abcdef")
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", str(tmp_path / "wsroot"))
    return app_module.create_app(
        llm_gateway=agent_gateway,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )


@pytest.fixture
async def tokens(client):
    await register(client, "obsadmin")
    await register(client, "obsuser")
    admin = await login(client, "obsadmin")
    user = await login(client, "obsuser")
    return {
        "admin": admin["access_token"],
        "user": user["access_token"],
        "user_id": user["user"]["id"],
        "admin_id": admin["user"]["id"],
    }


async def test_admin_observability_auth_and_parameter_validation(agent_client, tokens):
    for path in (
        "/api/admin/observability/overview",
        "/api/admin/observability/tools",
        "/api/admin/usage/timeseries",
    ):
        unauthorized = await agent_client.get(path)
        assert unauthorized.status_code == 401
        forbidden = await agent_client.get(path, headers=_auth(tokens["user"]))
        assert forbidden.status_code == 403
        ok = await agent_client.get(path, headers=_auth(tokens["admin"]))
        assert ok.status_code == 200, ok.text

    overview_empty = (
        await agent_client.get(
            "/api/admin/observability/overview",
            headers=_auth(tokens["admin"]),
        )
    ).json()
    assert overview_empty["runs"]["total"] == 0
    assert overview_empty["error_rate"] == 0.0
    assert overview_empty["latency_ms"] == {"avg": None, "p95": None}
    assert overview_empty["tools"] == []
    assert overview_empty["approvals"] == {
        "approved": 0,
        "rejected": 0,
        "cancelled": 0,
    }

    headers = _auth(tokens["admin"])
    for path in (
        "/api/admin/observability/overview",
        "/api/admin/observability/tools",
        "/api/admin/usage/timeseries",
    ):
        bad_time = await agent_client.get(path, params={"from": "not-a-time"}, headers=headers)
        assert bad_time.status_code == 400
        reversed_range = await agent_client.get(
            path,
            params={
                "from": "2026-12-21T00:00:00Z",
                "to": "2026-12-20T00:00:00Z",
            },
            headers=headers,
        )
        assert reversed_range.status_code == 400

    bad_group = await agent_client.get(
        "/api/admin/usage/timeseries",
        params={"group_by": "workspace"},
        headers=headers,
    )
    assert bad_group.status_code == 400
    bad_interval = await agent_client.get(
        "/api/admin/usage/timeseries",
        params={"interval": "hour"},
        headers=headers,
    )
    assert bad_interval.status_code == 400


async def test_overview_aggregates_runs_usage_tools_and_approvals(agent_client, agent_db, tokens):
    user_id = tokens["user_id"]
    workspace = await ensure_default_workspace(user_id, agent_db)
    session_id = "s-obs-overview"
    agent_db.add(
        ChatSession(
            session_id=session_id,
            user_id=user_id,
            kind="chat",
            workspace_id=workspace.id,
        )
    )
    await agent_db.commit()

    base = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.UTC)
    run_specs = [
        ("r1", "completed", base, {"latency_ms": 100, "llm_retries": 2, "llm_fallbacks": 1}),
        ("r2", "error", base + dt.timedelta(hours=1), {"latency_ms": 300}),
        ("r3", "cancelled", base + dt.timedelta(hours=2), {}),
        ("r4", "loop_cap", base + dt.timedelta(hours=3), None),
        ("r5", "quota_exceeded", base + dt.timedelta(hours=4), {"latency_ms": 200}),
        (
            "r-outside",
            "completed",
            base - dt.timedelta(days=20),
            {"latency_ms": 9999, "llm_retries": 9},
        ),
    ]
    for run_id, status, started_at, metrics in run_specs:
        agent_db.add(
            AgentRun(
                id=run_id,
                session_id=session_id,
                agent="chat",
                status=status,
                started_at=started_at,
                metrics=metrics,
            )
        )
    await agent_db.commit()

    await set_price(agent_db, "deepseek", "m1", 10.0, 20.0, 1.0)
    await set_price(agent_db, "deepseek", "m2", 10.0, 20.0, None)
    await record_usage(
        agent_db,
        user_id=user_id,
        workspace_id=workspace.id,
        session_id=session_id,
        run_id="usage-in",
        agent="chat",
        rows=[
            {
                "provider": "deepseek",
                "model": "m1",
                "prompt_tokens": 1000,
                "completion_tokens": 500,
                "cached_tokens": 200,
            },
            {
                "provider": "deepseek",
                "model": "m2",
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "cached_tokens": 0,
            },
        ],
        now=base + dt.timedelta(hours=1),
    )
    await record_usage(
        agent_db,
        user_id=user_id,
        workspace_id=workspace.id,
        session_id=session_id,
        run_id="usage-out",
        agent="chat",
        rows=[
            {
                "provider": "deepseek",
                "model": "m1",
                "prompt_tokens": 9999,
                "completion_tokens": 9999,
                "cached_tokens": 0,
            }
        ],
        now=base - dt.timedelta(days=20),
    )

    tool_events = [
        ("r1", "search", True, 100.0, base + dt.timedelta(minutes=1)),
        ("r1", "search", False, 300.0, base + dt.timedelta(minutes=2)),
        ("r1", "legacy", True, None, base + dt.timedelta(minutes=3)),
        ("r1", "search", True, 50.0, base - dt.timedelta(days=20)),
    ]
    for run_id, tool_name, ok, duration_ms, created_at in tool_events:
        payload = {"tool_name": tool_name, "ok": ok}
        if duration_ms is not None:
            payload["duration_ms"] = duration_ms
        agent_db.add(
            AgentEvent(
                session_id=session_id,
                run_id=run_id,
                agent="chat",
                kind="tool_result",
                payload=payload,
                created_at=created_at,
            )
        )
        agent_db.add(
            AgentEvent(
                session_id=session_id,
                run_id=run_id,
                agent="chat",
                kind="tool_call",
                payload={"tool_name": tool_name, "ok": ok},
                created_at=created_at,
            )
        )
    await agent_db.commit()

    approvals = [
        ("a1", "approved", base + dt.timedelta(minutes=5)),
        ("a2", "rejected", base + dt.timedelta(minutes=6)),
        ("a3", "cancelled", base + dt.timedelta(minutes=7)),
        ("a4", "expired", base + dt.timedelta(minutes=8)),
        ("a5", "pending", None),
        ("a6", "approved", base - dt.timedelta(days=20)),
    ]
    for approval_id, status, decided_at in approvals:
        agent_db.add(
            AgentApproval(
                id=approval_id,
                session_id=session_id,
                run_id="r1",
                agent="chat",
                tool="terminal",
                arguments={},
                status=status,
                decided_at=decided_at,
            )
        )
    await agent_db.commit()

    params = {
        "from": (base - dt.timedelta(days=1)).isoformat(),
        "to": (base + dt.timedelta(days=1)).isoformat(),
    }
    response = await agent_client.get(
        "/api/admin/observability/overview",
        params=params,
        headers=_auth(tokens["admin"]),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["from"] == params["from"]
    assert data["to"] == params["to"]
    assert data["runs"] == {
        "total": 5,
        "completed": 1,
        "error": 1,
        "cancelled": 1,
        "loop_cap": 1,
        "quota_exceeded": 1,
    }
    assert data["error_rate"] == pytest.approx(0.2)
    assert data["latency_ms"]["avg"] == pytest.approx(200.0)
    assert data["latency_ms"]["p95"] == pytest.approx(290.0)
    assert data["tokens"] == {
        "prompt": 1100,
        "completion": 550,
        "cached": 200,
    }
    assert data["cost_usd"] == pytest.approx(0.0202)
    assert data["llm_retries"] == 2
    assert data["llm_fallbacks"] == 1
    assert data["approvals"] == {
        "approved": 1,
        "rejected": 2,
        "cancelled": 1,
    }

    tools = {row["tool"]: row for row in data["tools"]}
    assert tools["search"]["tool"] == "search"
    assert tools["search"]["calls"] == 2
    assert tools["search"]["failures"] == 1
    assert tools["search"]["failure_rate"] == pytest.approx(0.5)
    assert tools["search"]["avg_duration_ms"] == pytest.approx(200.0)
    assert tools["legacy"]["calls"] == 1
    assert tools["legacy"]["failures"] == 0
    assert tools["legacy"]["avg_duration_ms"] is None

    tools_response = await agent_client.get(
        "/api/admin/observability/tools",
        params=params,
        headers=_auth(tokens["admin"]),
    )
    assert tools_response.status_code == 200
    assert tools_response.json()["tools"] == data["tools"]


async def test_overview_approvals_fall_back_to_resolved_events(agent_client, agent_db, tokens):
    user_id = tokens["user_id"]
    workspace = await ensure_default_workspace(user_id, agent_db)
    session_id = "s-obs-approval-events"
    agent_db.add(
        ChatSession(
            session_id=session_id,
            user_id=user_id,
            kind="chat",
            workspace_id=workspace.id,
        )
    )
    await agent_db.commit()
    now = dt.datetime.now(dt.UTC)
    for decision in ("approve", "reject", "cancel"):
        agent_db.add(
            AgentEvent(
                session_id=session_id,
                run_id=None,
                agent="chat",
                kind="approval_resolved",
                payload={
                    "kind": "approval_resolved",
                    "approval_id": f"a-{decision}",
                    "tool": "terminal",
                    "decision": decision,
                },
                created_at=now,
            )
        )
    await agent_db.commit()

    overview = await agent_client.get(
        "/api/admin/observability/overview",
        headers=_auth(tokens["admin"]),
    )
    assert overview.status_code == 200
    assert overview.json()["approvals"] == {
        "approved": 1,
        "rejected": 1,
        "cancelled": 1,
    }


async def test_usage_timeseries_groups_by_utc_day_and_dimension(agent_client, agent_db, tokens):
    user_id = tokens["user_id"]
    workspace = await ensure_default_workspace(user_id, agent_db)
    session_id = "s-obs-timeseries"
    agent_db.add(
        ChatSession(
            session_id=session_id,
            user_id=user_id,
            kind="chat",
            workspace_id=workspace.id,
        )
    )
    await agent_db.commit()

    await set_price(agent_db, "deepseek", "m1", 10.0, 20.0, 1.0)
    await set_price(agent_db, "deepseek", "m2", 10.0, 20.0, None)
    day1 = dt.datetime(2026, 12, 20, 23, 30, tzinfo=dt.UTC)
    day2 = dt.datetime(2026, 12, 21, 0, 30, tzinfo=dt.UTC)
    await record_usage(
        agent_db,
        user_id=user_id,
        workspace_id=workspace.id,
        session_id=session_id,
        run_id="ts-1",
        agent="chat",
        rows=[
            {
                "provider": "deepseek",
                "model": "m1",
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "cached_tokens": 0,
            }
        ],
        now=day1,
    )
    await record_usage(
        agent_db,
        user_id=user_id,
        workspace_id=workspace.id,
        session_id=session_id,
        run_id="ts-2",
        agent="chat",
        rows=[
            {
                "provider": "deepseek",
                "model": "m1",
                "prompt_tokens": 200,
                "completion_tokens": 100,
                "cached_tokens": 0,
            }
        ],
        now=day1 + dt.timedelta(minutes=5),
    )
    await record_usage(
        agent_db,
        user_id=user_id,
        workspace_id=workspace.id,
        session_id=session_id,
        run_id="ts-3",
        agent="resume",
        rows=[
            {
                "provider": "deepseek",
                "model": "m2",
                "prompt_tokens": 50,
                "completion_tokens": 25,
                "cached_tokens": 0,
            }
        ],
        now=day2,
    )

    params = {
        "from": dt.datetime(2026, 12, 20, 0, 0, tzinfo=dt.UTC).isoformat(),
        "to": dt.datetime(2026, 12, 22, 0, 0, tzinfo=dt.UTC).isoformat(),
    }
    headers = _auth(tokens["admin"])
    by_model = await agent_client.get(
        "/api/admin/usage/timeseries",
        params={**params, "group_by": "model", "interval": "day"},
        headers=headers,
    )
    assert by_model.status_code == 200, by_model.text
    body = by_model.json()
    assert body["group_by"] == "model"
    assert body["interval"] == "day"
    rows = body["rows"]
    assert [(row["date"], row["group"]) for row in rows] == [
        ("2026-12-20", "m1"),
        ("2026-12-21", "m2"),
    ]
    assert rows[0]["prompt_tokens"] == 300
    assert rows[0]["completion_tokens"] == 150
    assert rows[0]["calls"] == 2
    assert rows[0]["cost_usd"] == pytest.approx(0.006)
    assert rows[1]["prompt_tokens"] == 50
    assert rows[1]["completion_tokens"] == 25
    assert rows[1]["calls"] == 1
    assert rows[1]["cost_usd"] == pytest.approx(0.001)

    by_agent = (
        await agent_client.get(
            "/api/admin/usage/timeseries",
            params={**params, "group_by": "agent"},
            headers=headers,
        )
    ).json()["rows"]
    assert {(row["date"], row["group"]): row["calls"] for row in by_agent} == {
        ("2026-12-20", "chat"): 2,
        ("2026-12-21", "resume"): 1,
    }

    by_user = (
        await agent_client.get(
            "/api/admin/usage/timeseries",
            params={**params, "group_by": "user"},
            headers=headers,
        )
    ).json()["rows"]
    assert {(row["date"], row["group"]) for row in by_user} == {
        ("2026-12-20", user_id),
        ("2026-12-21", user_id),
    }


def _patch_rest_tools(monkeypatch, specs, *, execute=None):
    async def list_specs(self, ctx):
        return list(specs)

    async def default_execute(self, spec, args, ctx):
        return Observation(ok=True, text="ok")

    monkeypatch.setattr(RestMcpProxySource, "list_specs", list_specs)
    monkeypatch.setattr(RestMcpProxySource, "execute", execute or default_execute)


async def test_approval_decision_records_metric_span_and_overview(
    agent_client, agent_gateway, tokens, monkeypatch
):
    _patch_rest_tools(
        monkeypatch,
        [ToolSpec(name="update_order", description="更新订单", destructive=True)],
    )
    agent_gateway.script.append(
        LLMResponse(
            content="",
            tool_calls=[{"name": "update_order", "arguments": {}, "id": "c1"}],
            usage={"prompt_tokens": 10, "completion_tokens": 0},
            model="deepseek-chat",
        )
    )
    agent_gateway.script.append(
        LLMResponse(
            content="完成",
            usage={"prompt_tokens": 5, "completion_tokens": 2},
            model="deepseek-chat",
        )
    )
    headers = _auth(tokens["user"])
    response = await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "更新"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    pending = response.json()
    assert pending["status"] == "requires_approval"
    approval_id = pending["approval"]["id"]
    session_id = pending["session_id"]

    before_approve = _sample("approvals_total", {"decision": "approve"})
    before_tool = _sample("tool_calls_total", {"tool": "update_order", "ok": "true"})
    decided = await agent_client.post(
        f"/api/agents/general/chat/{session_id}/approvals/{approval_id}",
        json={"decision": "approve"},
        headers=headers,
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "completed"
    assert _sample("approvals_total", {"decision": "approve"}) == before_approve + 1
    assert _sample("tool_calls_total", {"tool": "update_order", "ok": "true"}) == before_tool + 1

    overview = await agent_client.get(
        "/api/admin/observability/overview",
        headers=_auth(tokens["admin"]),
    )
    assert overview.status_code == 200
    assert overview.json()["approvals"]["approved"] == 1


async def test_metrics_endpoint_disabled_returns_404(monkeypatch, live_server, agent_database_url):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setenv("AGENT_APPROVAL_TOKEN_KEY", "test-approval-key-0123456789abcdef")
    monkeypatch.setenv("AGENT_METRICS_ENABLED", "false")
    app = app_module.create_app(
        llm_gateway=FakeGateway(),
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )
    async with LifespanManager(app):
        async with async_client(app) as agent_client:
            response = await agent_client.get("/metrics")
    assert response.status_code == 404


def test_noop_span_propagates_exceptions():
    shutdown_tracing()
    with pytest.raises(ValueError, match="boom"):
        with span("noop.error"):
            raise ValueError("boom")


def test_span_error_records_status_when_enabled():
    context = _TracingContext()
    try:
        with pytest.raises(ValueError, match="boom"):
            with span("error.span"):
                raise ValueError("boom")
        spans = context.close()
    finally:
        shutdown_tracing()
    assert len(spans) == 1
    assert spans[0].status.status_code.name == "ERROR"
    assert spans[0].events
