"""工具抽象：ToolSource 协议、工具绑定解析与执行。

设计要点：
- ToolContext 每次请求构造，携带用户令牌等敏感信息，不进入 AgentSpec；
- ToolBinding 的 allow/deny 在解析阶段过滤，deny 优先；
- 同名工具按 source 顺序去重，最终按名称排序，保证发给模型的工具列表稳定；
- 业务失败用 Observation(ok=False) 表达；传输/认证失败向上抛，由应用层映射 502/401。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .models import Observation, ToolBinding, ToolSpec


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

    async def execute(self, name: str, arguments: Any, ctx: ToolContext) -> Observation:
        if name not in self._by_name:
            return Observation(ok=False, text=f"未知工具: {name}")
        if not isinstance(arguments, dict):
            return Observation(ok=False, text=f"工具参数必须是 JSON 对象: {name}")
        source, spec = self._by_name[name]
        observation = await source.execute(spec, arguments, ctx)
        # fail-closed：工具源没有显式声明时，按工具定义的默认信任等级回填。
        updates: dict[str, Any] = {}
        if observation.source is None:
            updates["source"] = spec.source
        if observation.trust == "unknown":
            updates["trust"] = spec.result_trust
        if updates:
            observation = observation.model_copy(update=updates)
        return observation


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

import time  # noqa: E402

import httpx  # noqa: E402

from .. import mcp_tools  # noqa: E402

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
    ):
        self._ttl = float(ttl)
        self._timeout = float(timeout)
        # 允许注入 httpx.AsyncClient 或等价的 async get(url, headers=..., timeout=...) 实现
        self._client = client
        self._cache: dict[str, tuple[float, list[ToolSpec]]] = {}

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
                    headers={"Authorization": f"Bearer {ctx.token}"},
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
        ok, payload = await mcp_tools.call_mcp_tool(
            spec.name,
            arguments,
            ctx.token,
            ctx.tool_bridge_url,
            client=self._client,
        )
        if ok:
            return Observation(
                ok=True,
                text=mcp_tools.tool_result_text(payload, source="mcp"),
                data=payload,
            )
        return Observation(ok=False, text=str(payload))
