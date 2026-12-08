"""模型网关：LLMGateway 协议、配置/响应对象与测试用 FakeGateway。

具体实现（litellm / OpenAI 兼容）在本模块内提供；契约：
- 网关不解析全局配置，调用方传入已合并的 LLMConfig；
- 工具调用统一返回 [{name, arguments: dict, id}]；
- 失败抛 LLMGatewayError(kind=auth|network|api)，由应用层映射 HTTP。
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx2
import openai


@dataclass(frozen=True)
class LLMConfig:
    """一次调用的生效配置（全局 + 会话覆盖的结果）。"""

    provider: str
    base_url: str
    api_key: str
    model: str
    reasoning_effort: str | None = None
    temperature: float = 0.3
    supports_effort: bool = True


@dataclass(frozen=True)
class LLMResponse:
    """一次模型调用的结果。

    ``reasoning`` 是供应商返回的思考内容，与正文 ``content`` 严格分离；
    供应商未返回时为空字符串。
    """

    content: str
    reasoning: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] | None = None
    cost: float | None = None
    cost_basis: str | None = None
    latency_ms: float | None = None


@dataclass(frozen=True)
class LLMStreamEvent:
    """流式调用中的单个事件。

    ``reasoning`` 非空表示思考内容增量，``text`` 非空表示正文增量；
    ``response`` 非空表示流结束，携带聚合后的完整响应
    （content / reasoning / tool_calls / usage / cost / latency_ms）。
    """

    text: str = ""
    reasoning: str = ""
    response: LLMResponse | None = None


class LLMGatewayError(Exception):
    """模型调用失败；kind 语义与现有 DeepseekError 一致。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class LLMGateway(Protocol):
    """异步模型网关协议；所有 I/O 在事件循环内完成，不使用线程池包裹同步客户端。"""

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> LLMResponse: ...

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> AsyncIterator[LLMStreamEvent]: ...


class FakeGateway:
    """脚本化假网关：按序弹出 LLMResponse，并记录每次入参。

    script 元素可以是 LLMResponse，也可以是 (content, tool_calls) 二元组。
    ``stream_chat`` 复用同一队列：先按 ``chunk_size`` 切分 reasoning，再切分
    content，最后产出携带完整响应的结束事件。
    """

    def __init__(self, script: list[Any] | None = None, *, chunk_size: int = 4):
        self.script: list[LLMResponse] = [
            item
            if isinstance(item, LLMResponse)
            else LLMResponse(content=item[0], tool_calls=item[1])
            for item in (script or [])
        ]
        self.seen: list[dict[str, Any]] = []
        self.stream_seen: list[dict[str, Any]] = []
        self.chunk_size = max(1, chunk_size)

    def add(
        self,
        content: str,
        tool_calls: list[dict[str, Any]] | None = None,
        *,
        reasoning: str = "",
    ) -> FakeGateway:
        self.script.append(
            LLMResponse(content=content, reasoning=reasoning, tool_calls=tool_calls or [])
        )
        return self

    def _pop_response(self) -> LLMResponse:
        if not self.script:
            raise AssertionError("FakeGateway 脚本已耗尽")
        item = self.script.pop(0)
        if isinstance(item, LLMResponse):
            return item
        content, tool_calls = item
        return LLMResponse(content=content or "", tool_calls=list(tool_calls or []))

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> LLMResponse:
        self.seen.append(
            {"messages": [dict(m) for m in messages], "tools": tools, "config": config}
        )
        return self._pop_response()

    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> AsyncIterator[LLMStreamEvent]:
        self.stream_seen.append(
            {"messages": [dict(m) for m in messages], "tools": tools, "config": config}
        )
        response = self._pop_response()
        reasoning = response.reasoning or ""
        content = response.content or ""
        # 思考内容先于正文产出，保证客户端先收到 reasoning 事件。
        for start in range(0, len(reasoning), self.chunk_size):
            yield LLMStreamEvent(reasoning=reasoning[start : start + self.chunk_size])
        for start in range(0, len(content), self.chunk_size):
            yield LLMStreamEvent(text=content[start : start + self.chunk_size])
        yield LLMStreamEvent(response=response)


# ---------------------------------------------------------------------------
# 具体实现：litellm 主实现 + openai SDK 兼容兜底
# ---------------------------------------------------------------------------

# reasoning_effort 的合法值；只有该集合内的值才下发，避免把任意字符串透传给上游。
_VALID_EFFORTS = ("low", "high", "max")

# 供应商 -> litellm 模型前缀。集中维护，业务代码不再重复判断供应商。
# deepseek 使用 litellm 自带的 deepseek 适配器；glm/custom 都是 OpenAI 兼容协议。
_DEFAULT_MODEL_PREFIXES: dict[str, str] = {
    "deepseek": "deepseek",
    "glm": "openai",
    "custom": "openai",
}
_FALLBACK_MODEL_PREFIX = "openai"

# 供应商/模型的缓存能力分类（见 design D4）。本次只走 auto 路径：不发送任何
# 缓存参数，依靠稳定前缀命中；explicit / none / unknown 都不发送缓存参数。
_AUTO_CACHE_PROVIDERS = frozenset({"deepseek", "openai"})
_EXPLICIT_CACHE_PROVIDERS = frozenset({"anthropic", "claude"})
# 已确认支持自动前缀缓存的 OpenAI 兼容模型前缀；未确认的模型保持 unknown。
_AUTO_CACHE_MODEL_PREFIXES = ("gpt-", "o1", "o3", "o4", "deepseek-")


def _import_litellm():
    """惰性导入 litellm。

    模块导入时不加载 litellm（首次导入较慢），只有真正发起模型调用时才导入，
    避免拖慢 agent 服务启动与纯单元测试。
    """
    try:
        import litellm
    except ImportError:  # pragma: no cover - 依赖缺失时的兜底
        raise LLMGatewayError("api", "litellm 未安装，无法调用模型服务") from None
    return litellm


def _normalize_provider(provider: str | None) -> str:
    """把 provider 归一化为小写；缺失时按 custom 处理。"""
    return (provider or "custom").strip().lower()


def _qualified_model(provider: str, model: str) -> str:
    """按供应商给模型名加 litellm 前缀；已带相同前缀时保持原样。"""
    prefix = _DEFAULT_MODEL_PREFIXES.get(provider, _FALLBACK_MODEL_PREFIX)
    if model.startswith(prefix + "/"):
        return model
    return f"{prefix}/{model}"


def provider_cache_capability(provider: str | None, model: str | None = None) -> str:
    """返回供应商/模型的缓存能力分类：auto / explicit / none / unknown。

    - ``auto``：自动前缀缓存（DeepSeek、已确认的 OpenAI 兼容模型），只依赖
      稳定前缀，不发送缓存参数；
    - ``explicit``：需要显式创建缓存（如 Anthropic），本次不启用；
    - ``none``：已确认没有缓存能力；
    - ``unknown``：未核实（GLM、custom 默认），不发送未经验证的缓存参数。

    未识别的供应商一律返回 ``unknown``，不假设 OpenAI 兼容地址都自动缓存。
    """
    normalized = _normalize_provider(provider)
    if normalized in _EXPLICIT_CACHE_PROVIDERS:
        return "explicit"
    if normalized in _AUTO_CACHE_PROVIDERS:
        return "auto"
    if normalized == "glm":
        # GLM 不同版本的缓存能力不一致，除非按模型核实，否则保持 unknown。
        return "unknown"
    model_name = (model or "").strip().lower()
    if "/" in model_name:
        model_name = model_name.split("/", 1)[1]
    if any(model_name.startswith(prefix) for prefix in _AUTO_CACHE_MODEL_PREFIXES):
        return "auto"
    return "unknown"


def _request_params(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    config: LLMConfig,
    model: str,
) -> dict[str, Any]:
    """构造各网关共用的请求参数。

    - temperature 始终透传；
    - reasoning_effort 仅在供应商支持且值为 low/high/max 时下发；
    - tools 非空时按 OpenAI function calling 格式发送，并让模型自动选择。
    """
    params: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": config.temperature,
    }
    effort = config.reasoning_effort
    if effort and config.supports_effort and effort in _VALID_EFFORTS:
        params["reasoning_effort"] = effort
    if tools:
        params["tools"] = tools
        params["tool_choice"] = "auto"
    return params


# 供应商常用的思考字段名；按顺序取第一个非空字符串。
_REASONING_FIELDS = ("reasoning_content", "reasoning", "thinking")


def _source_field(source: Any, key: str) -> Any:
    """从 dict / 对象 / litellm ``model_extra`` 中读取字段；缺失返回 None。"""
    if isinstance(source, dict):
        value = source.get(key)
        if value is not None:
            return value
        model_extra = source.get("model_extra")
    else:
        value = getattr(source, key, None)
        if value is not None:
            return value
        model_extra = getattr(source, "model_extra", None)
    if isinstance(model_extra, dict):
        return model_extra.get(key)
    return None


def _extract_reasoning(source: Any) -> str:
    """提取供应商返回的思考内容，与正文严格分离。

    兼容 ``reasoning_content`` / ``reasoning`` / ``thinking``，以及 dict、
    普通对象与 litellm 的 ``model_extra`` 形态。只返回非空字符串；字段缺失或
    值不是字符串时返回空串，不报错也不伪造内容。
    """
    if source is None:
        return ""
    for key in _REASONING_FIELDS:
        value = _source_field(source, key)
        if isinstance(value, str) and value:
            return value
    return ""


def _parse_completion(response: Any) -> tuple[str, list[dict[str, Any]], str]:
    """解析 OpenAI 风格的响应，返回 (content, tool_calls, reasoning)。

    tool_calls 的 arguments 是 JSON 字符串；解析失败按 API 类错误处理，
    不把空参数当成合法调用。reasoning 只来自思考字段，不并入 content。
    """
    choices = getattr(response, "choices", None)
    if not choices:
        # 200 却没有候选属于上游异常行为，按 api 错误处理，避免裸 IndexError。
        raise LLMGatewayError("api", "模型返回的响应没有 choices")
    message = choices[0].message
    content = getattr(message, "content", None) or ""
    reasoning = _extract_reasoning(message)
    try:
        tool_calls = [
            {
                "name": call.function.name,
                "arguments": json.loads(call.function.arguments),
                "id": call.id,
            }
            for call in (getattr(message, "tool_calls", None) or [])
        ]
    except (ValueError, TypeError, AttributeError) as exc:
        raise LLMGatewayError("api", f"模型返回的 tool_calls 无法解析: {exc}") from None
    return content, tool_calls, reasoning


# 归一化后的缓存用量字段；缺失字段不写入，绝不补零或推算。
_CACHE_TOKEN_KEYS = ("cache_hit_tokens", "cache_miss_tokens", "cache_write_tokens")


def _usage_value(raw: Any, key: str) -> Any:
    """从 dict 或对象形状的 usage 中取字段；缺失返回 None。"""
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw.get(key)
    return getattr(raw, key, None)


def _usage_int(value: Any) -> int | None:
    """把 usage 字段转成 int；None 或不可转换的值按缺失处理。"""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _extract_cache_usage(raw: Any) -> dict[str, int]:
    """把各供应商的缓存用量形状归一化为 cache_* 字段。

    兼容：
    - DeepSeek：``prompt_cache_hit_tokens`` / ``prompt_cache_miss_tokens``；
    - OpenAI 兼容：``prompt_tokens_details.cached_tokens`` 与顶层 ``cached_tokens``；
    - Anthropic / litellm：``cache_read_input_tokens`` / ``cache_creation_input_tokens``。

    只输出供应商实际上报的字段；缺失字段直接省略，避免把“未上报”误判为 0。
    """
    details = _usage_value(raw, "prompt_tokens_details")
    candidates: dict[str, tuple[Any, ...]] = {
        "cache_hit_tokens": (
            _usage_value(raw, "prompt_cache_hit_tokens"),
            _usage_value(raw, "cache_read_input_tokens"),
            _usage_value(details, "cached_tokens"),
            _usage_value(raw, "cached_tokens"),
        ),
        "cache_miss_tokens": (_usage_value(raw, "prompt_cache_miss_tokens"),),
        "cache_write_tokens": (_usage_value(raw, "cache_creation_input_tokens"),),
    }
    cache: dict[str, int] = {}
    for key, values in candidates.items():
        for value in values:
            parsed = _usage_int(value)
            if parsed is not None:
                cache[key] = parsed
                break
    return cache


def _extract_usage(response: Any) -> dict[str, int] | None:
    """从响应中提取 token 用量；没有 usage 时返回 None。"""
    raw = getattr(response, "usage", None)
    if raw is None:
        return None
    usage: dict[str, int] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        parsed = _usage_int(_usage_value(raw, key))
        if parsed is not None:
            usage[key] = parsed
    usage.update(_extract_cache_usage(raw))
    return usage or None


def _has_cache_usage(usage: dict[str, int] | None) -> bool:
    """usage 是否包含供应商上报的缓存字段（0 也算已上报）。"""
    return usage is not None and any(key in usage for key in _CACHE_TOKEN_KEYS)


def _safe_error_text(prefix: str, exc: BaseException, api_key: str) -> str:
    """拼装错误信息并剔除 API Key，避免密钥经异常消息或日志泄漏。"""
    text = f"{prefix}: {exc}"
    if api_key:
        text = text.replace(api_key, "***")
    return text


def _litellm_error_kind(litellm: Any, exc: BaseException) -> str:
    """把 litellm 异常归类为 auth / network / api。

    litellm 的异常类在不同版本间可能增减，因此用 getattr 取类名并过滤缺失项，
    避免在错误处理路径上再抛 AttributeError。
    """

    def _classes(*names: str) -> tuple[type, ...]:
        return tuple(
            cls for cls in (getattr(litellm, name, None) for name in names) if isinstance(cls, type)
        )

    if isinstance(exc, _classes("AuthenticationError", "PermissionDeniedError")):
        return "auth"
    network_errors = _classes(
        "APIConnectionError", "Timeout", "CompletionTimeout", "SDKTimeout"
    ) + (TimeoutError, ConnectionError, OSError)
    if isinstance(exc, network_errors):
        return "network"
    return "api"


def _openai_error_kind(exc: BaseException) -> str:
    """把 OpenAI SDK 异常归类为 auth / network / api，与非流式路径一致。"""
    if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return "auth"
    if isinstance(exc, (openai.APIConnectionError, httpx2.HTTPError, OSError)):
        return "network"
    return "api"


def _stream_delta(
    chunk: Any,
) -> tuple[str, str, Any, dict[str, int] | None]:
    """从流式 chunk 中取出正文增量、思考增量、工具调用增量与 usage。

    tool_calls 分片只用于聚合，不产生文本；usage 通常出现在最后一个空 choices
    的 chunk 上，也可能完全没有。思考内容与正文分别返回，绝不合并。
    """
    choices = getattr(chunk, "choices", None) or []
    usage = _extract_usage(chunk)
    if not choices:
        return "", "", (), usage
    delta = getattr(choices[0], "delta", None)
    if delta is None:
        return "", "", (), usage
    text = getattr(delta, "content", None) or ""
    reasoning = _extract_reasoning(delta)
    tool_calls = getattr(delta, "tool_calls", None) or ()
    return text, reasoning, tool_calls, usage


class _StreamToolCallAccumulator:
    """按 index 聚合流式 tool_calls 分片。"""

    def __init__(self) -> None:
        self._calls: dict[int, dict[str, str]] = {}

    def add(self, delta: Any) -> None:
        index = getattr(delta, "index", 0)
        if index is None:
            index = 0
        entry = self._calls.setdefault(int(index), {"id": "", "name": "", "arguments": ""})
        call_id = getattr(delta, "id", None)
        if call_id:
            entry["id"] = str(call_id)
        function = getattr(delta, "function", None)
        if function is None:
            return
        name = getattr(function, "name", None)
        if name:
            entry["name"] = str(name)
        arguments = getattr(function, "arguments", None)
        if arguments:
            entry["arguments"] += str(arguments)

    def finalize(self) -> list[dict[str, Any]]:
        """把累积的字符串参数解析为 dict；非法 JSON / 非对象按 API 错误处理。"""
        calls: list[dict[str, Any]] = []
        for index in sorted(self._calls):
            entry = self._calls[index]
            raw = entry["arguments"]
            try:
                arguments = json.loads(raw)
            except (ValueError, TypeError) as exc:
                raise LLMGatewayError("api", f"流式 tool_calls 参数无法解析: {exc}") from None
            if not isinstance(arguments, dict):
                raise LLMGatewayError("api", "流式 tool_calls 参数不是 JSON 对象")
            calls.append({"name": entry["name"], "arguments": arguments, "id": entry["id"]})
        return calls


async def _open_completion_stream(
    create: Callable[..., Any],
    params: dict[str, Any],
    *,
    classify: Callable[[BaseException], str],
    api_key: str,
    prefix: str,
) -> tuple[Any | None, Any | None]:
    """打开流式请求并预取第一个 chunk，返回 (iterator, first_chunk)。

    优先带 ``stream_options={"include_usage": True}``；若在产出任何 chunk 前
    因 API 类错误失败，去掉该参数重试一次。auth/network 错误不重试。
    """
    attempts = [
        {**params, "stream": True, "stream_options": {"include_usage": True}},
        {**params, "stream": True},
    ]
    for index, request in enumerate(attempts):
        try:
            stream = await create(**request)
            iterator = stream.__aiter__()
            first_chunk = await iterator.__anext__()
        except StopAsyncIteration:
            return None, None
        except Exception as exc:  # 流式握手/首个 chunk 的错误统一在此归类
            kind = classify(exc)
            if index == 0 and kind == "api":
                continue
            raise LLMGatewayError(kind, _safe_error_text(prefix, exc, api_key)) from None
        return iterator, first_chunk
    raise LLMGatewayError("api", f"{prefix}: 上游流式调用失败")


async def _consume_completion_stream(
    iterator: Any | None,
    first_chunk: Any | None,
    *,
    started: float,
    model: str,
    classify: Callable[[BaseException], str],
    api_key: str,
    prefix: str,
    cost_fn: Callable[[str, dict[str, int] | None], float | None] | None = None,
    cache_cost_fn: Callable[[str, dict[str, int] | None], float | None] | None = None,
) -> AsyncIterator[LLMStreamEvent]:
    """消费流式 chunk：先产出思考增量、再产出文本增量，结束后产出完整响应。"""
    accumulator = _StreamToolCallAccumulator()
    parts: list[str] = []
    reasoning_parts: list[str] = []
    usage: dict[str, int] | None = None
    chunk = first_chunk
    try:
        while chunk is not None and iterator is not None:
            text, reasoning, tool_deltas, chunk_usage = _stream_delta(chunk)
            if chunk_usage is not None:
                usage = chunk_usage
            for delta in tool_deltas:
                accumulator.add(delta)
            # 同一分片同时包含思考与正文时，先推思考事件，再推正文事件。
            if reasoning:
                reasoning_parts.append(reasoning)
                yield LLMStreamEvent(reasoning=reasoning)
            if text:
                parts.append(text)
                yield LLMStreamEvent(text=text)
            try:
                chunk = await iterator.__anext__()
            except StopAsyncIteration:
                break
    except LLMGatewayError:
        raise
    except Exception as exc:  # 已开始输出后的错误：按既有分类抛出，由调用方转 error 事件
        kind = classify(exc)
        raise LLMGatewayError(kind, _safe_error_text(prefix, exc, api_key)) from None

    tool_calls = accumulator.finalize()
    latency_ms = (time.monotonic() - started) * 1000.0
    cost = None
    if cost_fn is not None:
        try:
            cost = cost_fn(model, usage)
        except Exception:
            cost = None
    cache_aware_cost = None
    if cache_cost_fn is not None:
        try:
            cache_aware_cost = cache_cost_fn(model, usage)
        except Exception:
            cache_aware_cost = None
    if cache_aware_cost is not None:
        cost = cache_aware_cost
    yield LLMStreamEvent(
        response=LLMResponse(
            content="".join(parts),
            reasoning="".join(reasoning_parts),
            tool_calls=tool_calls,
            usage=usage,
            cost=cost,
            cost_basis=_cost_basis(usage, cache_aware_cost),
            latency_ms=latency_ms,
        )
    )


def _cost_basis(usage: dict[str, int] | None, cache_aware_cost: float | None) -> str | None:
    """返回成本口径：无缓存 token 为 None；能按缓存价计算为 cache_aware。

    有缓存 token 但拿不到缓存价格时，沿用非缓存价格估算并标为 upper_bound。
    """
    if not _has_cache_usage(usage):
        return None
    return "cache_aware" if cache_aware_cost is not None else "upper_bound"


def _model_cost_info(litellm: Any, model: str) -> dict[str, Any] | None:
    """从 litellm 的模型定价表中查找模型信息；先精确匹配再退回去掉前缀的名字。"""
    costs = getattr(litellm, "model_cost", None)
    if not isinstance(costs, dict):
        return None
    keys = [model]
    if "/" in model:
        keys.append(model.split("/", 1)[1])
    for key in keys:
        info = costs.get(key)
        if isinstance(info, dict):
            return info
    return None


def _litellm_cache_aware_cost(
    litellm: Any, model: str, usage: dict[str, int] | None
) -> float | None:
    """按 litellm 定价中的缓存价计算成本；缺少必要价格时返回 None。

    假设 ``cache_hit_tokens`` 是 ``prompt_tokens`` 的子集（OpenAI / DeepSeek
    语义），``cache_write_tokens`` 按额外写入计费。
    """
    if not usage:
        return None
    hit = usage.get("cache_hit_tokens")
    write = usage.get("cache_write_tokens")
    if hit is None and write is None:
        return None
    prompt = usage.get("prompt_tokens")
    if prompt is None:
        return None
    pricing = _model_cost_info(litellm, model)
    if pricing is None:
        return None
    input_price = pricing.get("input_cost_per_token")
    output_price = pricing.get("output_cost_per_token")
    if input_price is None or output_price is None:
        return None
    read_price = pricing.get("cache_read_input_token_cost")
    write_price = pricing.get("cache_creation_input_token_cost")
    if hit and read_price is None:
        return None
    if write and write_price is None:
        return None
    completion = usage.get("completion_tokens") or 0
    uncached_prompt = max(prompt - (hit or 0), 0)
    cost = uncached_prompt * input_price + completion * output_price
    if hit:
        assert read_price is not None
        cost += hit * read_price
    if write:
        assert write_price is not None
        cost += write * write_price
    return cost


def _litellm_stream_cost(litellm: Any, model: str, usage: dict[str, int] | None) -> float | None:
    """按流结束时的 token 用量估算成本；信息不足或失败返回 None。"""
    if not usage:
        return None
    return litellm.completion_cost(
        model=model,
        prompt_tokens=usage.get("prompt_tokens") or 0,
        completion_tokens=usage.get("completion_tokens") or 0,
    )


class LitellmGateway:
    """基于 litellm 的默认模型网关。

    - deepseek -> ``deepseek/<model>``；
    - glm / custom -> ``openai/<model>`` + ``api_base=<config.base_url>``；
    - 统一解析工具调用、用量、成本与耗时，并把异常归类为 auth/network/api。
    """

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> LLMResponse:
        """异步调用一次模型，返回统一格式的 LLMResponse。"""
        litellm = _import_litellm()
        provider = _normalize_provider(config.provider)
        model = _qualified_model(provider, config.model)
        params = _request_params(messages, tools, config, model)
        params["api_key"] = config.api_key
        if provider != "deepseek" and config.base_url:
            # GLM 与自定义供应商都走 OpenAI 兼容协议，必须显式指定地址。
            params["api_base"] = config.base_url

        started = time.monotonic()
        try:
            response = await litellm.acompletion(**params)
        except Exception as exc:  # litellm 的异常层次较杂，统一在此归类
            kind = _litellm_error_kind(litellm, exc)
            raise LLMGatewayError(
                kind, _safe_error_text("模型调用失败", exc, config.api_key)
            ) from None
        latency_ms = (time.monotonic() - started) * 1000.0

        content, tool_calls, reasoning = _parse_completion(response)
        usage = _extract_usage(response)
        cache_aware_cost = _litellm_cache_aware_cost(litellm, model, usage)
        if cache_aware_cost is not None:
            cost = cache_aware_cost
        else:
            try:
                cost = litellm.completion_cost(response)
            except Exception:
                # 供应商未提供价格信息或响应结构不可识别时，只记 token 与耗时。
                cost = None
        return LLMResponse(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            usage=usage,
            cost=cost,
            cost_basis=_cost_basis(usage, cache_aware_cost),
            latency_ms=latency_ms,
        )

    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> AsyncIterator[LLMStreamEvent]:
        """流式调用模型，逐段产出文本，结束时产出完整 LLMResponse。"""
        litellm = _import_litellm()
        provider = _normalize_provider(config.provider)
        model = _qualified_model(provider, config.model)
        params = _request_params(messages, tools, config, model)
        params["api_key"] = config.api_key
        if provider != "deepseek" and config.base_url:
            params["api_base"] = config.base_url

        started = time.monotonic()

        def classify(exc: BaseException) -> str:
            return _litellm_error_kind(litellm, exc)

        iterator, first_chunk = await _open_completion_stream(
            litellm.acompletion,
            params,
            classify=classify,
            api_key=config.api_key,
            prefix="模型流式调用失败",
        )
        async for event in _consume_completion_stream(
            iterator,
            first_chunk,
            started=started,
            model=model,
            classify=classify,
            api_key=config.api_key,
            prefix="模型流式调用失败",
            cost_fn=lambda m, u: _litellm_stream_cost(litellm, m, u),
            cache_cost_fn=lambda m, u: _litellm_cache_aware_cost(litellm, m, u),
        ):
            yield event


class OpenAICompatibleGateway:
    """基于 openai SDK 的兜底网关，与 LLMGateway 协议一致。

    litellm 与现有 openai/httpx2 版本冲突时可直接切换本实现；请求参数、
    工具解析与错误分类语义与 LitellmGateway 保持一致。
    """

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> LLMResponse:
        """异步调用一次 OpenAI 兼容接口，返回统一格式的 LLMResponse。"""
        params = _request_params(messages, tools, config, config.model)
        started = time.monotonic()
        try:
            client = openai.AsyncOpenAI(api_key=config.api_key, base_url=config.base_url)
            response = await client.chat.completions.create(**params)
        except (openai.AuthenticationError, openai.PermissionDeniedError) as exc:
            raise LLMGatewayError(
                "auth", _safe_error_text("模型认证失败", exc, config.api_key)
            ) from None
        except (openai.APIConnectionError, httpx2.HTTPError, OSError) as exc:
            raise LLMGatewayError(
                "network", _safe_error_text("连不上模型服务", exc, config.api_key)
            ) from None
        except openai.OpenAIError as exc:
            raise LLMGatewayError(
                "api", _safe_error_text("模型 API 调用失败", exc, config.api_key)
            ) from None
        latency_ms = (time.monotonic() - started) * 1000.0

        content, tool_calls, reasoning = _parse_completion(response)
        usage = _extract_usage(response)
        return LLMResponse(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            usage=usage,
            cost=None,
            cost_basis=_cost_basis(usage, None),
            latency_ms=latency_ms,
        )

    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> AsyncIterator[LLMStreamEvent]:
        """以 OpenAI 兼容方式流式调用，语义与 LitellmGateway.stream_chat 一致。"""
        params = _request_params(messages, tools, config, config.model)
        client = openai.AsyncOpenAI(api_key=config.api_key, base_url=config.base_url)
        started = time.monotonic()
        iterator, first_chunk = await _open_completion_stream(
            client.chat.completions.create,
            params,
            classify=_openai_error_kind,
            api_key=config.api_key,
            prefix="模型流式调用失败",
        )
        async for event in _consume_completion_stream(
            iterator,
            first_chunk,
            started=started,
            model=config.model,
            classify=_openai_error_kind,
            api_key=config.api_key,
            prefix="模型流式调用失败",
        ):
            yield event
