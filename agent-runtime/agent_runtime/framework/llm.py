"""模型网关：LLMGateway 协议、配置/响应对象与兼容适配器。

具体实现（litellm / OpenAI 兼容）由并行泳道补齐；本模块只定义契约：
- 网关不解析全局配置，调用方传入已合并的 LLMConfig；
- 工具调用统一返回 [{name, arguments: dict, id}]；
- 失败抛 LLMGatewayError(kind=auth|network|api)，由应用层映射 HTTP。
"""

from __future__ import annotations

import inspect
import json
import time
from collections.abc import Callable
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
    """一次模型调用的结果。"""

    content: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] | None = None
    cost: float | None = None
    latency_ms: float | None = None


class LLMGatewayError(Exception):
    """模型调用失败；kind 语义与现有 DeepseekError 一致。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class LLMGateway(Protocol):
    """同步模型网关协议。"""

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> LLMResponse:
        ...


class CallableGateway:
    """把旧的 ``deepseek(messages, tools=..., temperature=...)`` callable 适配成网关。

    兼容层与现有测试使用；生产路径应注入真正的 LLMGateway。
    """

    def __init__(
        self,
        fn: Callable[..., tuple[str, list[dict[str, Any]]]],
        session_override: dict[str, Any] | None = None,
    ):
        self._fn = fn
        self._session_override = session_override
        try:
            self._accepts_override = (
                "session_override" in inspect.signature(fn).parameters
            )
        except (TypeError, ValueError):
            self._accepts_override = False

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "messages": messages,
            "tools": tools,
            "temperature": config.temperature,
        }
        if self._accepts_override:
            override = dict(self._session_override or {})
            override.setdefault("model", config.model)
            override.setdefault("reasoning_effort", config.reasoning_effort)
            kwargs["session_override"] = override
        content, tool_calls = self._fn(**kwargs)
        return LLMResponse(content=content or "", tool_calls=list(tool_calls or []))


class FakeGateway:
    """脚本化假网关：按序弹出 LLMResponse，并记录每次入参。

    script 元素可以是 LLMResponse，也可以是 (content, tool_calls) 二元组。
    """

    def __init__(self, script: list[Any] | None = None):
        self.script: list[LLMResponse] = [
            item if isinstance(item, LLMResponse) else LLMResponse(content=item[0], tool_calls=item[1])
            for item in (script or [])
        ]
        self.seen: list[dict[str, Any]] = []

    def add(self, content: str, tool_calls: list[dict[str, Any]] | None = None) -> FakeGateway:
        self.script.append(LLMResponse(content=content, tool_calls=tool_calls or []))
        return self

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> LLMResponse:
        self.seen.append({"messages": [dict(m) for m in messages], "tools": tools, "config": config})
        if not self.script:
            raise AssertionError("FakeGateway 脚本已耗尽")
        return self.script.pop(0)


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


def _parse_completion(response: Any) -> tuple[str, list[dict[str, Any]]]:
    """解析 OpenAI 风格的响应，返回 (content, tool_calls)。

    tool_calls 的 arguments 是 JSON 字符串；解析失败按 API 类错误处理，
    不把空参数当成合法调用。
    """
    choices = getattr(response, "choices", None)
    if not choices:
        # 200 却没有候选属于上游异常行为，按 api 错误处理，避免裸 IndexError。
        raise LLMGatewayError("api", "模型返回的响应没有 choices")
    message = choices[0].message
    content = getattr(message, "content", None) or ""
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
    return content, tool_calls


def _extract_usage(response: Any) -> dict[str, int] | None:
    """从响应中提取 token 用量；没有 usage 时返回 None。"""
    raw = getattr(response, "usage", None)
    if raw is None:
        return None
    usage: dict[str, int] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = raw.get(key) if isinstance(raw, dict) else getattr(raw, key, None)
        if value is not None:
            usage[key] = int(value)
    return usage or None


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
            cls
            for cls in (getattr(litellm, name, None) for name in names)
            if isinstance(cls, type)
        )

    if isinstance(exc, _classes("AuthenticationError", "PermissionDeniedError")):
        return "auth"
    network_errors = _classes(
        "APIConnectionError", "Timeout", "CompletionTimeout", "SDKTimeout"
    ) + (TimeoutError, ConnectionError, OSError)
    if isinstance(exc, network_errors):
        return "network"
    return "api"


class LitellmGateway:
    """基于 litellm 的默认模型网关。

    - deepseek -> ``deepseek/<model>``；
    - glm / custom -> ``openai/<model>`` + ``api_base=<config.base_url>``；
    - 统一解析工具调用、用量、成本与耗时，并把异常归类为 auth/network/api。
    """

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> LLMResponse:
        """调用一次模型，返回统一格式的 LLMResponse。"""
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
            response = litellm.completion(**params)
        except Exception as exc:  # litellm 的异常层次较杂，统一在此归类
            kind = _litellm_error_kind(litellm, exc)
            raise LLMGatewayError(
                kind, _safe_error_text("模型调用失败", exc, config.api_key)
            ) from None
        latency_ms = (time.monotonic() - started) * 1000.0

        content, tool_calls = _parse_completion(response)
        usage = _extract_usage(response)
        try:
            cost = litellm.completion_cost(response)
        except Exception:
            # 供应商未提供价格信息或响应结构不可识别时，只记 token 与耗时。
            cost = None
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            cost=cost,
            latency_ms=latency_ms,
        )


class OpenAICompatibleGateway:
    """基于 openai SDK 的兜底网关，与 LLMGateway 协议一致。

    litellm 与现有 openai/httpx2 版本冲突时可直接切换本实现；请求参数、
    工具解析与错误分类语义与 LitellmGateway 保持一致。
    """

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> LLMResponse:
        """调用一次 OpenAI 兼容接口，返回统一格式的 LLMResponse。"""
        params = _request_params(messages, tools, config, config.model)
        started = time.monotonic()
        try:
            client = openai.OpenAI(api_key=config.api_key, base_url=config.base_url)
            response = client.chat.completions.create(**params)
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

        content, tool_calls = _parse_completion(response)
        usage = _extract_usage(response)
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            cost=None,
            latency_ms=latency_ms,
        )
