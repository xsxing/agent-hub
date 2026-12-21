"""工具抽象：ToolSource 协议、工具绑定解析与执行。

设计要点：
- ToolContext 每次请求构造，携带用户令牌等敏感信息，不进入 AgentSpec；
- ToolBinding 的 allow/deny 在解析阶段过滤，deny 优先；
- 同名工具按 source 顺序去重，最终按名称排序，保证发给模型的工具列表稳定；
- 业务失败用 Observation(ok=False) 表达；传输/认证失败向上抛，由应用层映射 502/401。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from .. import mcp_tools
from ..observability import (
    record_tool_cache,
    record_tool_retry,
)
from .models import (
    Observation,
    ToolBinding,
    ToolSpec,
    is_read_only_tool,
    is_write_tool,
)
from .tool_cache import (
    ToolResultCache as ToolResultCache,
)
from .tool_cache import (
    cache_key,
    get_idempotency_cache,
    get_read_cache,
    set_cache_capacity,
)
from .tool_cache import (
    reset_tool_caches as reset_tool_caches,
)


@dataclass
class ToolContext:
    """一次工具调用所需的请求级上下文。"""

    token: str
    tool_bridge_url: str
    user_id: int
    session_id: str
    agent_name: str
    # 会话所属工作区；有值时工作区工具按它做作用域校验与 sandbox 挂载。
    workspace_id: str | None = None
    hub_server_url: str | None = None
    workspace: Any | None = None
    cancel_check: Callable[[], bool | Awaitable[bool]] | None = None
    # 请求级 AsyncSession 与 Settings：知识库/技能工具在同一次请求事务内读写。
    db_session: Any | None = None
    settings: Any | None = None
    app_config: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class ToolSource(Protocol):
    """工具来源：负责声明工具并提供异步执行。"""

    name: str

    async def list_specs(self, ctx: ToolContext) -> list[ToolSpec]: ...

    async def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation: ...


ToolExecutor = Callable[
    [ToolSpec, dict[str, Any], ToolContext],
    Awaitable[Observation],
]


class StaticToolSource:
    """静态工具来源：schema 与异步执行器都在代码里，无网络发现。"""

    def __init__(self, name: str, specs: list[ToolSpec], executor: ToolExecutor):
        self.name = name
        self._specs = list(specs)
        self._executor = executor

    async def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        return list(self._specs)

    async def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        return await self._executor(spec, arguments, ctx)


@dataclass(frozen=True)
class ResolvedTools:
    """一次运行解析后的工具集合。"""

    specs: list[ToolSpec]
    _by_name: dict[str, tuple[ToolSource, ToolSpec]]

    def openai_definitions(self) -> list[dict[str, Any]]:
        return [spec.to_openai() for spec in self.specs]

    def has(self, name: str) -> bool:
        return name in self._by_name

    def spec(self, name: str) -> ToolSpec | None:
        entry = self._by_name.get(name)
        return entry[1] if entry is not None else None

    async def execute(
        self,
        name: str,
        arguments: Any,
        ctx: ToolContext,
        *,
        use_cache: bool = True,
        use_idempotency: bool = True,
    ) -> Observation:
        if name not in self._by_name:
            return Observation(ok=False, text=f"未知工具: {name}")
        if not isinstance(arguments, dict):
            return Observation(ok=False, text=f"工具参数必须是 JSON 对象: {name}")
        source, spec = self._by_name[name]
        settings = ctx.settings
        metrics_enabled = bool(getattr(settings, "metrics_enabled", True))

        # 读缓存只对只读、非破坏性工具生效；未提供 Settings 时保持旧行为（不缓存）。
        read_only = is_read_only_tool(spec)
        cacheable = read_only and not spec.destructive and not is_write_tool(spec.name)
        cache_ttl = _tool_cache_ttl(settings, default=0)
        idempotency_ttl = _tool_cache_ttl(settings, default=60)
        if settings is not None:
            max_entries = int(getattr(settings, "tool_cache_max_entries", 0) or 0)
            if max_entries > 0:
                set_cache_capacity(max_entries)

        read_key = (
            cache_key(
                session_id=ctx.session_id,
                tool_name=name,
                arguments=arguments,
                source=spec.source,
                trust=spec.result_trust,
                version=spec.version,
            )
            if cacheable and cache_ttl > 0 and use_cache
            else None
        )
        if read_key is not None:
            cached = get_read_cache().get(read_key)
            if cached is not None:
                cached.meta["cache_hit"] = True
                record_tool_cache(name, "hit", enabled=metrics_enabled)
                return _with_tool_version(cached, spec)
            record_tool_cache(name, "miss", enabled=metrics_enabled)

        idem_key = (
            cache_key(
                session_id=ctx.session_id,
                tool_name=name,
                arguments=arguments,
                source=spec.source,
                trust=spec.result_trust,
                version=spec.version,
            )
            if spec.idempotent and idempotency_ttl > 0 and use_idempotency
            else None
        )
        if idem_key is not None:
            replay = get_idempotency_cache().get(idem_key)
            if replay is not None:
                replay.meta["idempotent_replay"] = True
                record_tool_cache(name, "replay", enabled=metrics_enabled)
                return _with_tool_version(replay, spec)

        try:
            observation = await _execute_with_timeout_and_retry(
                source,
                spec,
                arguments,
                ctx,
                retryable=read_only or spec.idempotent,
                metrics_enabled=metrics_enabled,
            )
        except BaseException:
            # 写工具即使异常/被取消也可能已产生副作用，保守清空会话读缓存。
            if not cacheable:
                get_read_cache().invalidate_session(ctx.session_id)
            raise
        # fail-closed：工具源没有显式声明时，按工具定义的默认信任等级回填。
        updates: dict[str, Any] = {}
        if observation.source is None:
            updates["source"] = spec.source
        if observation.trust == "unknown":
            updates["trust"] = spec.result_trust
        if spec.version and "tool_version" not in observation.meta:
            updates["meta"] = {**observation.meta, "tool_version": spec.version}
        if updates:
            observation = observation.model_copy(update=updates)

        if observation.ok:
            if read_key is not None:
                if get_read_cache().put(read_key, observation, cache_ttl):
                    record_tool_cache(name, "store", enabled=metrics_enabled)
            if idem_key is not None:
                get_idempotency_cache().put(idem_key, observation, idempotency_ttl)
        # 写工具（包含显式 read_only=False）执行后清空本会话读缓存，
        # 防止后续只读调用命中写前数据；即使失败/超时也保守清空。
        if not cacheable:
            get_read_cache().invalidate_session(ctx.session_id)
        return observation


def _with_tool_version(observation: Observation, spec: ToolSpec) -> Observation:
    if not spec.version or "tool_version" in observation.meta:
        return observation
    return observation.model_copy(
        update={"meta": {**observation.meta, "tool_version": spec.version}}
    )


def _tool_cache_ttl(settings: Any, *, default: float) -> float:
    if settings is None:
        return float(default)
    try:
        return float(getattr(settings, "tool_cache_ttl", default))
    except TypeError, ValueError:
        return float(default)


def _tool_timeout_seconds(spec: ToolSpec, ctx: ToolContext) -> float:
    if spec.timeout_seconds is not None:
        return float(spec.timeout_seconds)
    settings = ctx.settings
    configured = getattr(settings, "tool_timeout_seconds", 60.0) if settings is not None else 60.0
    try:
        timeout = float(configured)
    except TypeError, ValueError:
        timeout = 60.0
    return timeout if timeout > 0 else 0.0


def _tool_retry_settings(settings: Any, *, retryable: bool) -> tuple[int, float, float]:
    if not retryable:
        return 1, 0.0, 0.0
    # 未注入 Settings 时沿用默认 3 次尝试但不等待退避（测试/嵌入式调用快）。
    if settings is None:
        return 3, 0.0, 0.0
    default_attempts = 3
    try:
        attempts = int(getattr(settings, "tool_max_attempts", default_attempts) or 1)
    except TypeError, ValueError:
        attempts = default_attempts
    try:
        base = float(getattr(settings, "tool_backoff_base_seconds", 0.2) or 0.0)
    except TypeError, ValueError:
        base = 0.2
    try:
        maximum = float(getattr(settings, "tool_backoff_max_seconds", 2.0) or 0.0)
    except TypeError, ValueError:
        maximum = 2.0
    return max(1, attempts), max(0.0, base), max(0.0, maximum)


def _is_transient_tool_error(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError)):
        return True
    if isinstance(exc, httpx.TransportError):
        return True
    proxy_error = getattr(mcp_tools, "ToolProxyError", None)
    return bool(proxy_error is not None and isinstance(exc, proxy_error))


def _tool_error_observation(
    spec: ToolSpec,
    *,
    kind: str,
    message: str,
    attempts: int,
    timeout_seconds: float | None = None,
) -> Observation:
    meta: dict[str, Any] = {
        "error_kind": kind,
        "attempts": attempts,
        "retries": max(0, attempts - 1),
    }
    if timeout_seconds is not None:
        meta["timeout_seconds"] = timeout_seconds
    if spec.version:
        meta["tool_version"] = spec.version
    return Observation(ok=False, text=message, meta=meta)


async def _execute_with_timeout_and_retry(
    source: ToolSource,
    spec: ToolSpec,
    arguments: dict[str, Any],
    ctx: ToolContext,
    *,
    retryable: bool,
    metrics_enabled: bool,
) -> Observation:
    timeout = _tool_timeout_seconds(spec, ctx)
    attempts, backoff_base, backoff_max = _tool_retry_settings(ctx.settings, retryable=retryable)
    attempt = 0
    while True:
        attempt += 1
        try:
            if timeout > 0:
                observation = await asyncio.wait_for(
                    source.execute(spec, arguments, ctx), timeout=timeout
                )
            else:
                observation = await source.execute(spec, arguments, ctx)
            if attempt > 1:
                record_tool_retry(spec.name, attempt, enabled=metrics_enabled)
                observation = observation.model_copy(
                    update={
                        "meta": {
                            **observation.meta,
                            "attempts": attempt,
                            "retries": attempt - 1,
                        }
                    }
                )
            return observation
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            # wait_for 超时是本次调用的硬时限：直接映射为可读 Observation，
            # 不叠加重试，避免慢工具把请求放大 N 倍。
            label = f"{timeout:g} 秒" if timeout > 0 else "未知时长"
            return _tool_error_observation(
                spec,
                kind="timeout",
                message=f"工具执行超时（{label}）: {spec.name}",
                attempts=attempt,
                timeout_seconds=timeout if timeout > 0 else None,
            )
        except Exception as exc:
            auth_error = getattr(mcp_tools, "ToolAuthError", None)
            if auth_error is not None and isinstance(exc, auth_error):
                raise
            if _is_transient_tool_error(exc):
                if attempt < attempts:
                    await _sleep_backoff(attempt, backoff_base, backoff_max)
                    continue
                record_tool_retry(spec.name, attempt, enabled=metrics_enabled)
                return _tool_error_observation(
                    spec,
                    kind="transport_error",
                    message=f"工具服务暂时不可用: {exc}",
                    attempts=attempt,
                )
            raise


async def _sleep_backoff(attempt: int, base: float, maximum: float) -> None:
    if base <= 0:
        return
    delay = base * (2 ** max(0, attempt - 1))
    if maximum > 0:
        delay = min(delay, maximum)
    await asyncio.sleep(delay)


async def resolve_tools(binding: ToolBinding, ctx: ToolContext) -> ResolvedTools:
    """按 source 顺序发现、去重、过滤并排序工具。

    发现阶段的异常（如Tool Bridge不可达）不吞掉，交给应用层映射 502。
    """
    by_name: dict[str, tuple[ToolSource, ToolSpec]] = {}
    for source in binding.sources:
        for spec in await source.list_specs(ctx):
            if not binding.allowed(spec.name):
                continue
            # 未显式声明来源的 ToolSpec 用 ToolSource.name 回填，便于事件与前端识别。
            if spec.source == "unknown":
                spec = spec.model_copy(update={"source": source.name})
            if spec.name not in by_name:
                by_name[spec.name] = (source, spec)
    specs = sorted((spec for _, spec in by_name.values()), key=lambda s: s.name)
    return ResolvedTools(specs=specs, _by_name=by_name)


# ---------------------------------------------------------------------------
# 远程工具源
#
# 默认（也是唯一）远程来源是经 Tool Bridge 的 REST 代理（RestMcpProxySource）：
# Agent Runtime 不直连 Hub Server，工具调用统一由 Tool Bridge 校验令牌并转发。
# ---------------------------------------------------------------------------

# 需要提醒模型“执行前先确认”的破坏性工具（与 D4 一致）。
_DESTRUCTIVE_TOOLS = frozenset({"delete_resume"})

_DEFAULT_PARAMETERS = {"type": "object", "properties": {}}


def _rest_origin(tool_bridge_url: str) -> str:
    """把Tool Bridge地址归一成 origin：去掉末尾斜杠，并截掉可能附带的 /api 路径。"""
    origin = (tool_bridge_url or "").rstrip("/")
    if "/api" in origin:
        origin = origin.split("/api")[0]
    return origin


def _extract_error_detail(response: Any) -> str:
    """尽量从Tool Bridge的错误响应里取出可读原因，便于日志与排查。"""
    try:
        payload = response.json()
    except Exception:
        return ""
    if isinstance(payload, dict):
        return str(payload.get("message") or payload.get("error") or "")
    return ""


def _tool_spec_from_fields(name: str, description: str, parameters: Any, source: str) -> ToolSpec:
    """把远程发现的工具字段统一转成 ToolSpec。"""
    if not isinstance(parameters, dict) or not parameters:
        parameters = dict(_DEFAULT_PARAMETERS)
    return ToolSpec(
        name=name,
        description=description or "",
        parameters=parameters,
        source=source,
        destructive=name in _DESTRUCTIVE_TOOLS,
    )


class RestMcpProxySource:
    """经Tool Bridge REST 代理发现并执行 MCP 工具（默认工具源）。

    发现：``GET {origin}/api/tools``，带 ``Authorization: Bearer <token>``，
    结果按 origin 缓存 ``ttl`` 秒（只缓存工具列表，不缓存执行结果）。
    执行：复用 :func:`agent_runtime.mcp_tools.call_mcp_tool`，业务失败转
    ``Observation(ok=False)``，认证/传输异常原样向上由应用层映射 401/502。
    """

    name = "mcp-rest"

    def __init__(
        self,
        ttl: float = 60.0,
        timeout: float = 10.0,
        client: httpx.AsyncClient | None = None,
        extra_headers: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ):
        self._ttl = float(ttl)
        self._timeout = float(timeout)
        # 允许注入 httpx.AsyncClient 或等价的 async get(url, headers=..., timeout=...) 实现
        self._client = client
        merged_headers = dict(headers or {})
        merged_headers.update(extra_headers or {})
        self._extra_headers = {str(k): str(v) for k, v in merged_headers.items()}
        self._cache: dict[str, tuple[float, list[ToolSpec]]] = {}

    def _request_headers(self, ctx: ToolContext) -> dict[str, str]:
        """附加头：来源静态头 < 请求级 Settings/extra；用户 JWT 最后覆盖。"""
        headers = dict(self._extra_headers)
        settings = ctx.settings
        configured = getattr(settings, "mcp_extra_headers", None) if settings is not None else None
        if isinstance(configured, dict):
            headers.update({str(k): str(v) for k, v in configured.items()})
        for key in ("mcp_headers", "mcp_extra_headers"):
            extra = (ctx.extra or {}).get(key)
            if isinstance(extra, dict):
                headers.update({str(k): str(v) for k, v in extra.items()})
        headers["Authorization"] = f"Bearer {ctx.token}"
        return headers

    async def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        origin = _rest_origin(ctx.tool_bridge_url)
        if not origin:
            raise mcp_tools.ToolProxyError("未配置Tool Bridge地址，无法发现工具")
        now = time.monotonic()
        hit = self._cache.get(origin)
        if hit is not None and now < hit[0]:
            return list(hit[1])

        async with mcp_tools.http_client_scope(self._client, timeout=self._timeout) as http:
            try:
                response = await http.get(
                    f"{origin}/api/tools",
                    headers=self._request_headers(ctx),
                    timeout=self._timeout,
                )
            except httpx.HTTPError as e:
                raise mcp_tools.ToolProxyError(f"工具服务不可达: {e.__class__.__name__}") from None

        if response.status_code == 401:
            raise mcp_tools.ToolAuthError("Tool Bridge拒绝了该令牌，请重新登录")
        if not 200 <= response.status_code < 300:
            detail = _extract_error_detail(response)
            suffix = f": {detail}" if detail else ""
            raise mcp_tools.ToolProxyError(
                f"工具服务返回异常状态（HTTP {response.status_code}）{suffix}"
            )

        try:
            payload = response.json()
        except Exception:
            raise mcp_tools.ToolProxyError("工具服务响应格式异常") from None
        if not isinstance(payload, list):
            raise mcp_tools.ToolProxyError("工具服务响应格式异常")

        specs: list[ToolSpec] = []
        for item in payload:
            if not isinstance(item, dict):
                raise mcp_tools.ToolProxyError("工具服务响应格式异常")
            name = item.get("name")
            if not isinstance(name, str) or not name:
                raise mcp_tools.ToolProxyError("工具服务响应格式异常")
            description = item.get("description")
            if not isinstance(description, str):
                description = "" if description is None else str(description)
            parameters = item.get("inputSchema")
            if parameters is not None and not isinstance(parameters, dict):
                raise mcp_tools.ToolProxyError("工具服务响应格式异常")
            specs.append(_tool_spec_from_fields(name, description, parameters, self.name))

        self._cache[origin] = (now + self._ttl, specs)
        return list(specs)

    async def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        headers = self._request_headers(ctx)
        extra_headers = {k: v for k, v in headers.items() if k.lower() != "authorization"}
        ok, payload = await mcp_tools.call_mcp_tool(
            spec.name,
            arguments,
            ctx.token,
            ctx.tool_bridge_url,
            client=self._client,
            **({"extra_headers": extra_headers} if extra_headers else {}),
        )
        if ok:
            return Observation(
                ok=True,
                text=mcp_tools.tool_result_text(payload, source="mcp"),
                data=payload,
            )
        return Observation(ok=False, text=str(payload))


def __getattr__(name: str) -> Any:
    """延迟导出 OpenAPI 工具源，避免 tools <-> openapi 的循环导入。"""
    if name in {"OpenApiToolSource", "OpenAPIToolSource", "OpenApiSpecError"}:
        from . import openapi

        return getattr(openapi, name)
    if name == "build_openapi_source_from_settings":
        from . import openapi

        return openapi.build_openapi_source_from_settings
    raise AttributeError(name)
