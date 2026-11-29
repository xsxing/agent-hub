"""工具抽象：ToolSource 协议、工具绑定解析与执行。

设计要点：
- ToolContext 每次请求构造，携带用户令牌等敏感信息，不进入 AgentSpec；
- ToolBinding 的 allow/deny 在解析阶段过滤，deny 优先；
- 同名工具按 source 顺序去重，最终按名称排序，保证发给模型的工具列表稳定；
- 业务失败用 Observation(ok=False) 表达；传输/认证失败向上抛，由应用层映射 502/401。
"""

from __future__ import annotations

from collections.abc import Callable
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
    hub_server_url: str | None = None
    workspace: Any | None = None
    cancel_check: Callable[[], bool] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class ToolSource(Protocol):
    """工具来源：负责声明工具并提供执行。"""

    name: str

    def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        ...

    def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        ...


ToolExecutor = Callable[[ToolSpec, dict[str, Any], ToolContext], Observation]


class StaticToolSource:
    """静态工具来源：schema 与执行器都在代码里，无网络发现。"""

    def __init__(self, name: str, specs: list[ToolSpec], executor: ToolExecutor):
        self.name = name
        self._specs = list(specs)
        self._executor = executor

    def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        return list(self._specs)

    def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        return self._executor(spec, arguments, ctx)


@dataclass(frozen=True)
class ResolvedTools:
    """一次运行解析后的工具集合。"""

    specs: list[ToolSpec]
    _by_name: dict[str, tuple[ToolSource, ToolSpec]]

    def openai_definitions(self) -> list[dict[str, Any]]:
        return [spec.to_openai() for spec in self.specs]

    def has(self, name: str) -> bool:
        return name in self._by_name

    def execute(
        self, name: str, arguments: Any, ctx: ToolContext
    ) -> Observation:
        if name not in self._by_name:
            return Observation(ok=False, text=f"未知工具: {name}")
        if not isinstance(arguments, dict):
            return Observation(ok=False, text=f"工具参数必须是 JSON 对象: {name}")
        source, spec = self._by_name[name]
        return source.execute(spec, arguments, ctx)


def resolve_tools(binding: ToolBinding, ctx: ToolContext) -> ResolvedTools:
    """按 source 顺序发现、去重、过滤并排序工具。

    发现阶段的异常（如Tool Bridge不可达）不吞掉，交给应用层映射 502。
    """
    by_name: dict[str, tuple[ToolSource, ToolSpec]] = {}
    for source in binding.sources:
        for spec in source.list_specs(ctx):
            if not binding.allowed(spec.name):
                continue
            if spec.name not in by_name:
                by_name[spec.name] = (source, spec)
    specs = sorted((spec for _, spec in by_name.values()), key=lambda s: s.name)
    return ResolvedTools(specs=specs, _by_name=by_name)


# ---------------------------------------------------------------------------
# 远程工具源
#
# 默认来源是经Tool Bridge的 REST 代理（RestMcpProxySource）：Agent Runtime不直连Hub Server，
# 工具调用统一由Tool Bridge校验令牌并转发。FastMcpSource 仅供演示/排障直连Hub Server
# /mcp，由 preset 依据 AGENT_MCP_DIRECT 决定是否加入绑定，source 自身不读环境变量。
# ---------------------------------------------------------------------------

import asyncio  # noqa: E402  （追加实现，遵循“不改动上方已有代码”的约束）
import json  # noqa: E402
import time  # noqa: E402
from typing import Any as _Any  # noqa: E402

import requests  # noqa: E402

from .. import mcp_tools  # noqa: E402
from .config import Settings  # noqa: E402

# 需要提醒模型“执行前先确认”的破坏性工具（与 D4 一致）。
_DESTRUCTIVE_TOOLS = frozenset({"delete_resume"})

_DEFAULT_PARAMETERS = {"type": "object", "properties": {}}


def _rest_origin(tool_bridge_url: str) -> str:
    """把Tool Bridge地址归一成 origin：去掉末尾斜杠，并截掉可能附带的 /api 路径。"""
    origin = (tool_bridge_url or "").rstrip("/")
    if "/api" in origin:
        origin = origin.split("/api")[0]
    return origin


def _extract_error_detail(response: _Any) -> str:
    """尽量从Tool Bridge的错误响应里取出可读原因，便于日志与排查。"""
    try:
        payload = response.json()
    except Exception:
        return ""
    if isinstance(payload, dict):
        return str(payload.get("message") or payload.get("error") or "")
    return ""


def _tool_spec_from_fields(
    name: str, description: str, parameters: _Any, source: str
) -> ToolSpec:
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
        session: _Any | None = None,
    ):
        self._ttl = float(ttl)
        self._timeout = float(timeout)
        # 允许注入 requests.Session 或等价的 get(url, headers=..., timeout=...) 实现
        self._session = session if session is not None else requests.Session()
        self._cache: dict[str, tuple[float, list[ToolSpec]]] = {}

    def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        origin = _rest_origin(ctx.tool_bridge_url)
        if not origin:
            raise mcp_tools.ToolProxyError("未配置Tool Bridge地址，无法发现工具")
        now = time.monotonic()
        hit = self._cache.get(origin)
        if hit is not None and now < hit[0]:
            return list(hit[1])

        try:
            response = self._session.get(
                f"{origin}/api/tools",
                headers={"Authorization": f"Bearer {ctx.token}"},
                timeout=self._timeout,
            )
        except requests.RequestException as e:
            raise mcp_tools.ToolProxyError(
                f"工具服务不可达: {e.__class__.__name__}"
            ) from None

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
            specs.append(
                _tool_spec_from_fields(name, description, parameters, self.name)
            )

        self._cache[origin] = (now + self._ttl, specs)
        return list(specs)

    def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        ok, payload = mcp_tools.call_mcp_tool(
            spec.name, arguments, ctx.token, ctx.tool_bridge_url
        )
        if ok:
            return Observation(
                ok=True, text=mcp_tools.tool_result_text(payload), data=payload
            )
        return Observation(ok=False, text=str(payload))


# ---------------------------------------------------------------------------
# 可选：fastmcp 直连Hub Server /mcp（默认关闭，仅演示/排障）
# ---------------------------------------------------------------------------


def direct_mcp_enabled() -> bool:
    """是否启用 fastmcp 直连（读取 ``AGENT_MCP_DIRECT``，默认 False）。"""
    return Settings.from_env().mcp_direct


def _unwrap_exception(exc: BaseException) -> BaseException:
    """SDK 用任务组跑请求，错误外面常包着 ExceptionGroup，取出最里层。"""
    while isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
        exc = exc.exceptions[0]
    return exc


def _exception_status_code(exc: BaseException) -> int | None:
    """尽力从异常（或它的 response）里取 HTTP 状态码，兼容 fake 客户端。"""
    status = getattr(exc, "status_code", None)
    if status is None:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def _translate_fastmcp_error(exc: BaseException, url: str) -> Exception:
    """把 fastmcp/httpx/MCP 异常归类为框架的认证或传输异常。"""
    exc = _unwrap_exception(exc)
    if isinstance(exc, (mcp_tools.ToolAuthError, mcp_tools.ToolProxyError)):
        return exc
    if _exception_status_code(exc) in (401, 403):
        return mcp_tools.ToolAuthError("Hub Server拒绝了该令牌，请重新登录")
    # MCP JSON-RPC 的未认证错误码（与 tool-bridge 的约定一致）
    if getattr(exc, "code", None) == -32001:
        return mcp_tools.ToolAuthError("未通过 MCP 服务认证")
    return mcp_tools.ToolProxyError(
        f"无法直连 MCP 服务 {url}: {exc.__class__.__name__}: {exc}"
    )


def _run_async(coro: _Any) -> _Any:
    """在同步的 ToolSource 接口里执行 fastmcp 的异步调用。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    coro.close()
    raise RuntimeError("已经在事件循环里，请改用异步接口")


def _content_text(block: _Any) -> str | None:
    """从 fastmcp / MCP SDK 的内容块里取出文本；非文本块返回 None。"""
    if isinstance(block, dict):
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            return block["text"]
        return None
    if getattr(block, "type", None) == "text" or type(block).__name__ == "TextContent":
        text = getattr(block, "text", None)
        return text if isinstance(text, str) else None
    return None


def _tool_input_schema(tool: _Any) -> dict[str, Any]:
    """fastmcp 4.x 用 input_schema；兼容 camelCase 别名与旧版本字段。"""
    for attr in ("input_schema", "inputSchema", "parameters"):
        value = getattr(tool, attr, None)
        if isinstance(value, dict) and value:
            return value
    return dict(_DEFAULT_PARAMETERS)


class FastMcpSource:
    """用 fastmcp 客户端经 Streamable HTTP 直连Hub Server ``/mcp``（可选）。

    该来源绕过Tool Bridge，只应在演示/排障时由 preset 依据
    :func:`direct_mcp_enabled` 加入工具绑定；source 自身不判断环境变量。
    测试可注入 ``client_factory(url, headers)``，返回支持
    ``async with``、``list_tools()`` 与 ``call_tool()`` 的客户端。
    """

    name = "mcp-direct"

    def __init__(self, url: str | None = None, client_factory: _Any | None = None):
        self._url = url
        self._client_factory = client_factory or self._default_client_factory

    @staticmethod
    def _default_client_factory(url: str, headers: dict[str, str]) -> _Any:
        """构造默认的 fastmcp Streamable HTTP 客户端。"""
        from fastmcp.client import Client
        from fastmcp.client.transports import StreamableHttpTransport

        transport = StreamableHttpTransport(url, headers=headers)
        return Client(transport)

    def _resolve_url(self, ctx: ToolContext) -> str:
        url = self._url or ctx.hub_server_url
        if not url:
            raise mcp_tools.ToolProxyError("未配置 MCP 服务地址，无法直连")
        return url

    def _headers(self, ctx: ToolContext) -> dict[str, str]:
        return {"Authorization": f"Bearer {ctx.token}"}

    async def _alist_tools(self, url: str, headers: dict[str, str]) -> list[_Any]:
        client = self._client_factory(url, headers)
        async with client as connected:
            return list(await connected.list_tools())

    async def _acall_tool(
        self, url: str, headers: dict[str, str], name: str, arguments: dict[str, Any]
    ) -> _Any:
        client = self._client_factory(url, headers)
        async with client as connected:
            # raise_on_error=False：业务失败用 is_error 表达，不抛异常
            return await connected.call_tool(
                name, arguments, raise_on_error=False
            )

    def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        url = self._resolve_url(ctx)
        try:
            tools = _run_async(self._alist_tools(url, self._headers(ctx)))
        except Exception as exc:
            raise _translate_fastmcp_error(exc, url) from None

        specs: list[ToolSpec] = []
        for tool in tools:
            name = getattr(tool, "name", None)
            if not isinstance(name, str) or not name:
                raise mcp_tools.ToolProxyError("MCP 服务返回了缺少名称的工具")
            description = getattr(tool, "description", None)
            if not isinstance(description, str):
                description = "" if description is None else str(description)
            specs.append(
                _tool_spec_from_fields(
                    name, description, _tool_input_schema(tool), self.name
                )
            )
        return specs

    def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        url = self._resolve_url(ctx)
        try:
            result = _run_async(
                self._acall_tool(url, self._headers(ctx), spec.name, arguments)
            )
        except Exception as exc:
            raise _translate_fastmcp_error(exc, url) from None

        content = getattr(result, "content", None) or []
        texts = [text for text in (_content_text(block) for block in content) if text]
        text = "\n".join(texts)

        data = getattr(result, "structured_content", None)
        if data is None:
            data = getattr(result, "data", None)
        if not text and data is not None:
            text = json.dumps(data, ensure_ascii=False)
        if not text:
            text = str(getattr(result, "text", "") or "")

        return Observation(
            ok=not bool(getattr(result, "is_error", False)),
            text=text,
            data=data,
        )
