"""可观测性：可选 OpenTelemetry tracing、Prometheus 指标与安全封装。

约定：
- ``AGENT_OTEL_ENABLED=false`` 时所有 tracing 调用为 no-op，不创建 span、
  不注入请求头、不初始化 exporter；
- span 属性只允许结构化元数据（run/session/agent/provider/model/tool/ok/
  tokens/duration_ms 等），禁止消息正文、工具参数、API Key 与令牌；
- 指标对象在模块级注册到默认 ``REGISTRY``，多 worker 各自暴露，由 Prometheus
  多实例抓取；``AGENT_METRICS_ENABLED=false`` 时端点返回 404 且不记录。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator, Mapping, MutableMapping
from contextlib import contextmanager, suppress
from typing import Any

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.trace import Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from prometheus_client import REGISTRY, Counter, Histogram, generate_latest

logger = logging.getLogger(__name__)
_OTLP_SPAN_EXPORTER_CLASS = OTLPSpanExporter

# ---------------------------------------------------------------------------
# Prometheus 指标
# ---------------------------------------------------------------------------

agent_runs_total = Counter(
    "agent_runs_total",
    "已结束的 agent 运行次数（按 agent 与 stop_reason）",
    ["agent", "stop_reason"],
)
agent_run_duration_seconds = Histogram(
    "agent_run_duration_seconds",
    "agent 运行耗时（秒）",
    ["agent"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300),
)
llm_calls_total = Counter(
    "llm_calls_total",
    "模型调用次数（按 provider、实际模型与结果）",
    ["provider", "model", "outcome"],
)
llm_call_duration_seconds = Histogram(
    "llm_call_duration_seconds",
    "单次模型调用耗时（秒）",
    ["provider", "model"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
llm_retries_total = Counter(
    "llm_retries_total",
    "模型调用重试次数（attempts - 1）",
    ["provider", "model"],
)
llm_fallbacks_total = Counter(
    "llm_fallbacks_total",
    "模型调用 fallback 次数（fallback_index 累计）",
    ["provider", "model"],
)
tool_calls_total = Counter(
    "tool_calls_total",
    "工具调用次数（按工具与成功/失败）",
    ["tool", "ok"],
)
tool_call_duration_seconds = Histogram(
    "tool_call_duration_seconds",
    "工具执行耗时（秒）",
    ["tool"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
approvals_total = Counter(
    "approvals_total",
    "审批决策次数（decision: approve / reject / cancel）",
    ["decision"],
)
tokens_total = Counter(
    "tokens_total",
    "模型 token 用量（kind: prompt / completion / cached）",
    ["provider", "model", "kind"],
)
tool_cache_total = Counter(
    "tool_cache_total",
    "工具结果缓存/幂等事件（result: hit / miss / store / replay）",
    ["tool", "result"],
)
tool_retries_total = Counter(
    "tool_retries_total",
    "工具调用传输错误重试次数",
    ["tool"],
)
tool_batches_total = Counter(
    "tool_batches_total",
    "工具调用批次次数（mode: parallel / sequential）",
    ["mode"],
)
tool_batch_duration_seconds = Histogram(
    "tool_batch_duration_seconds",
    "工具调用批次墙钟耗时（秒）",
    ["mode"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
output_safety_total = Counter(
    "output_safety_total",
    "输出安全检查与脱敏次数（action: block / redact / warn；category 为命中类别）",
    ["agent", "action", "category"],
)
citation_checks_total = Counter(
    "citation_checks_total",
    "引用校验次数（required 与结果 ok）",
    ["agent", "required", "ok"],
)


def _label(value: Any, default: str = "unknown") -> str:
    text = str(value).strip() if value is not None else ""
    return text or default


def _decision_label(decision: Any) -> str:
    raw = _label(decision, "unknown").lower()
    return {
        "approved": "approve",
        "rejected": "reject",
        "cancelled": "cancel",
        "canceled": "cancel",
        "expired": "reject",
    }.get(raw, raw)


def record_run(
    agent: str,
    stop_reason: str,
    duration_seconds: float,
    *,
    enabled: bool = True,
) -> None:
    """记录一次已结束运行的次数与耗时。"""
    if not enabled:
        return
    try:
        agent_label = _label(agent)
        reason_label = _label(stop_reason)
        agent_runs_total.labels(agent=agent_label, stop_reason=reason_label).inc()
        agent_run_duration_seconds.labels(agent=agent_label).observe(
            max(0.0, float(duration_seconds or 0.0))
        )
    except Exception:  # noqa: BLE001 - 指标失败不影响业务
        logger.debug("记录运行指标失败", exc_info=True)


def record_llm_call(
    provider: str,
    model: str,
    outcome: str = "ok",
    duration_seconds: float = 0.0,
    *,
    retries: int = 0,
    fallbacks: int = 0,
    enabled: bool = True,
) -> None:
    """记录一次模型调用、耗时及重试/fallback 次数。"""
    if not enabled:
        return
    try:
        provider_label = _label(provider)
        model_label = _label(model)
        outcome_label = _label(outcome)
        duration = max(0.0, float(duration_seconds or 0.0))
        llm_calls_total.labels(
            provider=provider_label, model=model_label, outcome=outcome_label
        ).inc()
        llm_call_duration_seconds.labels(provider=provider_label, model=model_label).observe(
            duration
        )
        if int(retries or 0) > 0:
            llm_retries_total.labels(provider=provider_label, model=model_label).inc(int(retries))
        if int(fallbacks or 0) > 0:
            llm_fallbacks_total.labels(provider=provider_label, model=model_label).inc(
                int(fallbacks)
            )
    except Exception:  # noqa: BLE001
        logger.debug("记录模型调用指标失败", exc_info=True)


def record_tool_call(
    tool: str,
    ok: bool = False,
    duration_seconds: float = 0.0,
    *,
    enabled: bool = True,
) -> None:
    """记录一次工具调用结果与耗时。"""
    if not enabled:
        return
    try:
        tool_label = _label(tool)
        ok_label = "true" if ok else "false"
        duration = max(0.0, float(duration_seconds or 0.0))
        tool_calls_total.labels(tool=tool_label, ok=ok_label).inc()
        tool_call_duration_seconds.labels(tool=tool_label).observe(duration)
    except Exception:  # noqa: BLE001
        logger.debug("记录工具调用指标失败", exc_info=True)


def record_tool_cache(tool: str, result: str, *, count: int = 1, enabled: bool = True) -> None:
    """记录工具缓存/幂等重放事件（hit/miss/store/replay）。"""
    if not enabled:
        return
    try:
        amount = max(1, int(count or 0))
        tool_cache_total.labels(tool=_label(tool), result=_label(result)).inc(amount)
    except Exception:  # noqa: BLE001
        logger.debug("记录工具缓存指标失败", exc_info=True)


def record_tool_retry(tool: str, attempts: int, *, enabled: bool = True) -> None:
    """记录工具调用重试次数（attempts - 1）。"""
    if not enabled:
        return
    try:
        retries = max(0, int(attempts or 0) - 1)
        if retries > 0:
            tool_retries_total.labels(tool=_label(tool)).inc(retries)
    except Exception:  # noqa: BLE001
        logger.debug("记录工具重试指标失败", exc_info=True)


def record_tool_batch(
    mode: str,
    duration_seconds: float,
    *,
    size: int = 1,
    enabled: bool = True,
) -> None:
    """记录一次工具批次（parallel/sequential）的次数、耗时与调用数。"""
    if not enabled:
        return
    try:
        label = _label(mode)
        tool_batches_total.labels(mode=label).inc()
        tool_batch_duration_seconds.labels(mode=label).observe(
            max(0.0, float(duration_seconds or 0.0))
        )
        if int(size or 0) > 0:
            tool_batches_total.labels(mode=label).inc(0)
    except Exception:  # noqa: BLE001
        logger.debug("记录工具批次指标失败", exc_info=True)


def record_approval(decision: str, count: int = 1, *, enabled: bool = True) -> None:
    """记录审批决策次数；decision 归一为 approve/reject/cancel。"""
    if not enabled:
        return
    try:
        amount = int(count or 0)
        if amount <= 0:
            return
        approvals_total.labels(decision=_decision_label(decision)).inc(amount)
    except Exception:  # noqa: BLE001
        logger.debug("记录审批指标失败", exc_info=True)


def record_tokens(
    provider: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cached_tokens: int = 0,
    *,
    enabled: bool = True,
) -> None:
    """记录 prompt / completion / cached token 增量。"""
    if not enabled:
        return
    try:
        provider_label = _label(provider)
        model_label = _label(model)
        for kind, value in (
            ("prompt", int(prompt_tokens or 0)),
            ("completion", int(completion_tokens or 0)),
            ("cached", int(cached_tokens or 0)),
        ):
            if value > 0:
                tokens_total.labels(provider=provider_label, model=model_label, kind=kind).inc(
                    value
                )
    except Exception:  # noqa: BLE001
        logger.debug("记录 token 指标失败", exc_info=True)


def record_output_safety(
    agent: str,
    action: str,
    categories: Any = (),
    *,
    enabled: bool = True,
) -> None:
    """记录一次输出安全动作（拦截/脱敏/告警）；按类别计数。"""
    if not enabled:
        return
    try:
        agent_label = _label(agent)
        action_label = _label(action)
        items = [str(item) for item in categories or () if str(item)]
        if not items:
            items = ["none"]
        for category in items:
            output_safety_total.labels(
                agent=agent_label,
                action=action_label,
                category=_label(category),
            ).inc()
    except Exception:  # noqa: BLE001 - 指标失败不影响业务
        logger.debug("记录输出安全指标失败", exc_info=True)


def record_citation_check(
    agent: str,
    required: bool,
    ok: bool,
    *,
    enabled: bool = True,
) -> None:
    """记录一次引用校验结果。"""
    if not enabled:
        return
    try:
        citation_checks_total.labels(
            agent=_label(agent),
            required="true" if required else "false",
            ok="true" if ok else "false",
        ).inc()
    except Exception:  # noqa: BLE001
        logger.debug("记录引用校验指标失败", exc_info=True)


def metrics_payload() -> bytes:
    """返回 Prometheus 文本暴露格式。"""
    return generate_latest(REGISTRY)


# ---------------------------------------------------------------------------
# Tracing
# ---------------------------------------------------------------------------

_INIT_LOCK = threading.Lock()
_tracer_provider: TracerProvider | None = None
_tracer: trace.Tracer | None = None
_tracing_key: tuple[Any, ...] | None = None
_PROPAGATOR = TraceContextTextMapPropagator()

_UNSAFE_ATTRIBUTE_KEYS = frozenset(
    {
        "content",
        "message",
        "messages",
        "arguments",
        "args",
        "prompt",
        "system_prompt",
        "reasoning",
        "api_key",
        "authorization",
        "cookie",
        "password",
        "secret",
        "token",
        "access_token",
        "refresh_token",
    }
)
_UNSAFE_SUFFIXES = (
    "_api_key",
    "_token",
    "_secret",
    "_password",
    "_authorization",
    "_cookie",
)


def _is_unsafe_attribute_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in _UNSAFE_ATTRIBUTE_KEYS:
        return True
    return lowered.endswith(_UNSAFE_SUFFIXES)


def _coerce_attribute(value: Any) -> bool | int | float | str | None:
    if value is None:
        return None
    if isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


class SpanHandle:
    """span 的安全句柄；tracing 关闭时所有写入自动忽略。"""

    __slots__ = ("_span", "_explicit_duration")

    def __init__(self, otel_span: Any | None = None) -> None:
        self._span = otel_span
        self._explicit_duration = False

    def set_attribute(self, key: str, value: Any) -> None:
        if key == "duration_ms":
            self._explicit_duration = True
        coerced = _coerce_attribute(value)
        if self._span is None or coerced is None or _is_unsafe_attribute_key(key):
            return
        with suppress(Exception):
            self._span.set_attribute(key, coerced)

    def set_attributes(self, attributes: Mapping[str, Any]) -> None:
        for key, value in attributes.items():
            self.set_attribute(key, value)


def _duration_ms(started: float) -> float:
    return round((time.monotonic() - started) * 1000.0, 3)


def _record_span_error(otel_span: Any, exc: BaseException) -> None:
    try:
        if isinstance(exc, Exception):
            otel_span.record_exception(exc)
        otel_span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
    except Exception:  # noqa: BLE001 - tracer 失败不影响业务
        logger.debug("记录 span 异常失败", exc_info=True)


def _normalize_trace_endpoint(endpoint: str) -> str:
    """把 OTLP base URL 归一为 /v1/traces 信号端点。"""
    text = endpoint.rstrip("/")
    if text.endswith("/v1/traces"):
        return text
    return f"{text}/v1/traces"


@contextmanager
def span(
    name: str,
    /,
    *,
    attributes: Mapping[str, Any] | None = None,
    ignore_exceptions: tuple[type[BaseException], ...] = (),
    **extra_attributes: Any,
) -> Iterator[SpanHandle]:
    """创建一个安全 span；未启用 tracing 时为 no-op。

    正常或异常退出时自动写入 ``duration_ms``（除非调用方已显式设置）；
    未被忽略的异常会 ``record_exception`` 并标记 ERROR 状态后原样抛出。
    """
    tracer = _tracer
    if tracer is None:
        yield SpanHandle()
        return

    all_attributes: dict[str, Any] = {}
    if attributes:
        all_attributes.update(attributes)
    all_attributes.update(extra_attributes)

    started = time.monotonic()
    with tracer.start_as_current_span(name) as otel_span:
        handle = SpanHandle(otel_span)
        for key, value in all_attributes.items():
            handle.set_attribute(key, value)
        try:
            yield handle
        except BaseException as exc:
            if not handle._explicit_duration:
                handle.set_attribute("duration_ms", _duration_ms(started))
            if not isinstance(exc, ignore_exceptions):
                _record_span_error(otel_span, exc)
            raise
        else:
            if not handle._explicit_duration:
                handle.set_attribute("duration_ms", _duration_ms(started))


def inject_trace_headers(headers: MutableMapping[str, str]) -> MutableMapping[str, str]:
    """向出站 HTTP 请求头注入 W3C traceparent/tracestate（尽力而为）。"""
    if _tracer is None:
        return headers
    try:
        _PROPAGATOR.inject(headers)
    except Exception:  # noqa: BLE001 - 传播失败不影响请求
        logger.debug("注入 trace 请求头失败", exc_info=True)
    return headers


def _shutdown_locked() -> None:
    global _tracer_provider, _tracer, _tracing_key
    provider = _tracer_provider
    _tracer_provider = None
    _tracer = None
    _tracing_key = None
    if provider is not None:
        with suppress(Exception):
            provider.shutdown()


def shutdown_tracing() -> None:
    """关闭并重置 tracing provider（幂等；lifespan 结束时调用）。"""
    with _INIT_LOCK:
        _shutdown_locked()


def init_tracing(
    settings: Any,
    *,
    exporter: Any | None = None,
    tracer_provider: Any | None = None,
) -> None:
    """按配置初始化 OTel tracing；幂等，失败只记日志不阻断启动。

    ``exporter`` / ``tracer_provider`` 仅用于测试注入内存 exporter 或自定义
    provider；启用但仍未配置 endpoint 时使用默认 ``http://localhost:4318``。
    """
    global _tracer_provider, _tracer, _tracing_key

    enabled = bool(getattr(settings, "otel_enabled", False))
    if not enabled:
        # 未启用时不初始化 exporter，也不触碰已有 provider（保持 no-op）。
        return

    service_name = str(getattr(settings, "otel_service_name", "") or "").strip() or "agent-runtime"
    endpoint = (
        str(getattr(settings, "otel_exporter_otlp_endpoint", "") or "").strip()
        or "http://localhost:4318"
    )
    trace_endpoint = _normalize_trace_endpoint(endpoint)
    key = (service_name, endpoint, id(exporter), id(tracer_provider))

    with _INIT_LOCK:
        if (
            _tracer is not None
            and _tracing_key == key
            and exporter is None
            and tracer_provider is None
        ):
            return
        _shutdown_locked()
        try:
            provider = tracer_provider
            if provider is None:
                provider = TracerProvider(resource=Resource({"service.name": service_name}))
                if exporter is not None:
                    provider.add_span_processor(SimpleSpanProcessor(exporter))
                else:
                    otlp_exporter = OTLPSpanExporter(endpoint=trace_endpoint)
                    # 真实 OTLP exporter 走批处理；测试替换成内存 exporter 时立刻导出。
                    if isinstance(otlp_exporter, _OTLP_SPAN_EXPORTER_CLASS):
                        provider.add_span_processor(BatchSpanProcessor(otlp_exporter))
                    else:
                        provider.add_span_processor(SimpleSpanProcessor(otlp_exporter))
            tracer = provider.get_tracer("agent_runtime", "0.1.0")
        except Exception:  # noqa: BLE001 - tracing 初始化失败不阻断启动
            logger.warning("OpenTelemetry tracing 初始化失败，已降级为 no-op", exc_info=True)
            _tracer_provider = None
            _tracer = None
            _tracing_key = None
            return

        _tracer_provider = provider
        _tracer = tracer
        _tracing_key = key
        with suppress(Exception):
            trace.set_tracer_provider(provider)


__all__ = [
    "SpanHandle",
    "agent_run_duration_seconds",
    "agent_runs_total",
    "approvals_total",
    "init_tracing",
    "inject_trace_headers",
    "llm_call_duration_seconds",
    "llm_calls_total",
    "llm_fallbacks_total",
    "llm_retries_total",
    "metrics_payload",
    "record_approval",
    "record_llm_call",
    "record_run",
    "record_tokens",
    "record_tool_batch",
    "record_tool_cache",
    "record_tool_call",
    "record_tool_retry",
    "shutdown_tracing",
    "span",
    "tool_batch_duration_seconds",
    "tool_batches_total",
    "tool_cache_total",
    "tool_call_duration_seconds",
    "tool_calls_total",
    "tool_retries_total",
    "tokens_total",
]
