"""标准 MCP 服务端（官方 SDK）原生挂在 FastAPI 上。

- ``/mcp``（Streamable HTTP）、``/sse`` + ``/messages/``（SSE）由 SDK 的 ASGI
  应用处理；FastAPI 的 lifespan 显式组合各 session manager 的 lifespan。
- 鉴权在 ASGI 层完成：MCP 路径必须携带 ``Authorization: Bearer <access_token>``，
  用异步会话验签并回库确认用户，成功后把用户写入 ``scope["state"]``；失败直接
  返回 401（JSON-RPC error + 协议头），不进入 MCP 协议处理，日志不记录令牌。
- 用户身份与异步会话工厂通过 ContextVar 传给 tools/resources/prompts；
  handler 全部是 async 函数，直接调用异步业务函数，不再有同步应用上下文
  或 ``asyncio.to_thread`` 桥接。
"""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from mcp.server.context import HandlerResult, ServerRequestContext
from mcp.server.mcpserver import Context, MCPServer, UserMessage
from mcp.server.mcpserver.exceptions import ResourceNotFoundError
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolResult, TextContent
from mcp_types import Resource as MCPResource
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import orders as _orders  # noqa: F401  导入即注册工具
from . import resumes as _resumes  # noqa: F401  导入即注册工具
from .auth import (
    CurrentUser,
    peek_current_user,
    reset_current_user,
    set_current_user,
    user_from_access_token,
)
from .extensions import reset_session_factory, set_session_factory
from .models import Order, Resume
from .tools import TOOLS, call_tool

logger = logging.getLogger(__name__)

# 与旧 HTTP 实现保持一致的未认证错误码（JSON-RPC 服务端自定义区间）
UNAUTHORIZED = -32001
WWW_AUTHENTICATE = 'Bearer realm="agent-hub"'


MCP_PATH = "/mcp"


def _is_mcp_path(path: str) -> bool:
    return (
        path == MCP_PATH
        or path == "/sse"
        or path in ("/messages", "/messages/")
        or path.startswith("/messages/")
    )


# ---------- ASGI Bearer 鉴权 ----------


def _header(scope: Scope, name: bytes) -> str:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return value.decode("latin-1")
    return ""


def _jsonrpc_unauthorized(message: str) -> bytes:
    body = {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": UNAUTHORIZED, "message": message, "data": {"http_status": 401}},
    }
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


class MCPBearerAuth:
    """校验所有 MCP 传输的 Bearer 令牌，并把用户写入请求 state。

    非 MCP 路径（``/api``、``/health`` 等）原样放行，由 FastAPI 自己处理鉴权。
    """

    def __init__(
        self,
        app: ASGIApp,
        session_factory: async_sessionmaker[AsyncSession],
    ):
        self.app = app
        self.session_factory = session_factory

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _is_mcp_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return

        header = _header(scope, b"authorization")
        try:
            if not header.startswith("Bearer "):
                raise HTTPException(
                    status_code=401, detail={"code": "unauthorized", "message": "缺少令牌"}
                )
            token = header[len("Bearer ") :].strip()
            async with self.session_factory() as session:
                user = await user_from_access_token(token, session)
                user_state = {
                    "id": user.id,
                    "username": user.username,
                    "role": user.role,
                }
        except HTTPException as exc:
            # 只记录原因（错误码/说明），绝不记录令牌本身
            detail: dict[str, Any] = exc.detail if isinstance(exc.detail, dict) else {}
            logger.warning("MCP 认证失败: %s", detail.get("message", "unauthorized"))
            body = _jsonrpc_unauthorized(str(detail.get("message", "需要登录")))
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", WWW_AUTHENTICATE.encode("latin-1")),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        scope.setdefault("state", {})["user"] = user_state
        await self.app(scope, receive, send)


class _RequestUserMiddleware:
    """MCP 请求级中间件：把 ASGI state 中的用户与会话工厂放到 ContextVar。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    async def __call__(
        self,
        ctx: ServerRequestContext[Any, Any],
        call_next: Callable[[ServerRequestContext[Any, Any]], Awaitable[HandlerResult]],
    ) -> HandlerResult:
        request = ctx.request
        state = request.scope.get("state", {}) if request is not None else {}
        user = state.get("user")
        if not isinstance(user, Mapping) or "id" not in user:
            raise MCPError(code=UNAUTHORIZED, message="需要登录")
        current = CurrentUser(
            id=int(user["id"]),
            username=str(user.get("username", "")),
            role=str(user.get("role", "user")),
        )
        user_token = set_current_user(current)
        factory_token = set_session_factory(self.session_factory)
        try:
            return await call_next(ctx)
        finally:
            reset_session_factory(factory_token)
            reset_current_user(user_token)


def _require_user() -> CurrentUser:
    user = peek_current_user()
    if user is None:
        raise MCPError(code=UNAUTHORIZED, message="需要登录")
    return user


def _progress_token(ctx: Context[Any, Any]) -> str | int | None:
    """读取 ``params._meta.progressToken``；没有 token 时返回 None。"""
    meta = ctx.request_context.meta
    if not meta:
        return None
    token = meta.get("progress_token")
    if isinstance(token, bool):  # bool 是 int 的子类，协议不接受
        return None
    return token if isinstance(token, int | str) else None


async def _user_resources(
    session_factory: async_sessionmaker[AsyncSession], user: CurrentUser
) -> list[MCPResource]:
    async with session_factory() as session:
        order_ids = (
            await session.scalars(
                select(Order.id).where(Order.owner_id == user.id).order_by(Order.id)
            )
        ).all()
        resume_ids = (
            await session.scalars(
                select(Resume.id).where(Resume.user_id == user.id).order_by(Resume.id)
            )
        ).all()
    resources: list[MCPResource] = [
        MCPResource(
            uri=f"agent-hub://orders/{order_id}",
            name=f"order-{order_id}",
            description="当前用户的订单",
            mime_type="application/json",
        )
        for order_id in order_ids
    ]
    resources.extend(
        MCPResource(
            uri=f"agent-hub://resumes/{resume_id}",
            name=f"resume-{resume_id}",
            description="当前用户的简历",
            mime_type="application/json",
        )
        for resume_id in resume_ids
    )
    return resources


def _health_text() -> str:
    return json.dumps({"status": "ok", "server": "hub-server", "tools": len(TOOLS)})


# ---------- 工具包装 ----------


def _make_tool_wrapper(
    name: str, spec: Mapping[str, Any]
) -> Callable[..., Awaitable[CallToolResult]]:
    """把 async ``call_tool`` 包装成 SDK 工具函数，保留原参数签名与结果形状。"""

    def raw_arguments(ctx: Context[Any, Any], fallback: dict[str, Any]) -> dict[str, Any]:
        # SDK 会按 wrapper 的参数注解做一次 pydantic 校验（例如 int -> float）。
        # 旧 /mcp 直接把 JSON 参数交给 call_tool，为保持结果文本（如 add(1, 2) == "3"）
        # 与参数默认值语义不变，这里优先使用 wire 上的原始 arguments。
        params = ctx.request_context.params
        if isinstance(params, Mapping):
            raw = params.get("arguments")
            if isinstance(raw, dict):
                return raw
        return fallback

    async def wrapper(ctx: Context[Any, Any], **arguments: Any) -> CallToolResult:
        _require_user()
        report = _progress_token(ctx) is not None
        if report:
            await ctx.report_progress(0, total=1, message="开始执行")
        try:
            text, is_error = await call_tool(name, raw_arguments(ctx, arguments))
        finally:
            if report:
                await ctx.report_progress(1, total=1, message="执行完成")
        return CallToolResult(content=[TextContent(type="text", text=text)], is_error=is_error)

    # SDK 用 inspect.signature(fn) 生成 inputSchema；这里复用原工具签名，
    # 注册后再把 advertised schema 覆盖成 TOOLS 中的权威定义。
    wrapper.__signature__ = inspect.signature(spec["handler"], eval_str=True)  # type: ignore[attr-defined]
    wrapper.__name__ = name
    wrapper.__doc__ = str(spec["description"])
    return wrapper


# ---------- 传输协商 ----------


def _parse_accept(scope: Scope) -> tuple[bool, bool]:
    accept = _header(scope, b"accept")
    types = [part.strip().split(";")[0].strip().lower() for part in accept.split(",")]
    wildcard = "*/*" in types
    has_json = wildcard or any(t in ("application/json", "application/*") for t in types)
    has_sse = wildcard or any(t in ("text/event-stream", "text/*") for t in types)
    return has_json, has_sse


def _scope_with_accept(scope: Scope, accept: str) -> Scope:
    headers = [(key, value) for key, value in scope.get("headers", []) if key.lower() != b"accept"]
    headers.append((b"accept", accept.encode("latin-1")))
    return {**scope, "headers": headers}


class _MCPTransportRouter:
    """按 ``Accept`` 在 JSON 响应模式与 SSE 响应模式之间选择。"""

    def __init__(self, sse_app: ASGIApp, json_app: ASGIApp):
        self.sse_app = sse_app
        self.json_app = json_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        has_json, has_sse = _parse_accept(scope)
        if scope.get("method") == "POST" and has_json and not has_sse:
            await self.json_app(scope, receive, send)
            return
        # SDK 的 SSE 响应模式要求 Accept 同时包含两种类型；客户端只声明其一
        # 时在这里补齐，响应仍然按 SSE 返回。
        scope = _scope_with_accept(scope, "application/json, text/event-stream")
        await self.sse_app(scope, receive, send)


# ---------- 构建 MCPServer ----------


class HubMCPServer(MCPServer[Any]):
    """在 SDK MCPServer 基础上让 ``resources/list`` 包含当前用户的实例资源。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession], **kwargs: Any):
        super().__init__(**kwargs)
        self.session_factory = session_factory

    async def list_resources(self) -> list[MCPResource]:
        resources = list(await super().list_resources())
        user = peek_current_user()
        if user is not None:
            resources.extend(await _user_resources(self.session_factory, user))
        return resources


def _register_tools(server: MCPServer[Any]) -> None:
    for name, spec in TOOLS.items():
        wrapper = _make_tool_wrapper(name, spec)
        server.add_tool(
            wrapper,
            name=name,
            description=str(spec["description"]),
            structured_output=False,
        )
        registered = server._tool_manager.get_tool(name)  # noqa: SLF001 - SDK 无自定义 schema API
        if registered is not None:
            registered.parameters = dict(spec["inputSchema"])


def _register_resources(server: MCPServer[Any]) -> None:
    @server.resource(
        "agent-hub://health",
        name="health",
        description="Hub Server 健康状态与已注册工具数量",
        mime_type="application/json",
    )
    async def health_resource() -> str:
        return _health_text()

    @server.resource(
        "agent-hub://users/me",
        name="users/me",
        description="当前登录用户的 id、用户名与角色",
        mime_type="application/json",
    )
    async def users_me_resource() -> str:
        user = _require_user()
        return json.dumps(
            {"id": user.id, "username": user.username, "role": user.role},
            ensure_ascii=False,
        )

    @server.resource(
        "agent-hub://orders/{id}",
        name="order",
        description="按编号读取当前用户可访问的订单",
        mime_type="application/json",
    )
    async def order_resource(id: str, ctx: Context[Any, Any]) -> str:
        _require_user()
        try:
            order_id = int(id)
        except ValueError:
            raise ResourceNotFoundError(f"订单不存在: {id}") from None
        text, is_error = await call_tool("query_order", {"order_id": order_id})
        if is_error:
            raise ResourceNotFoundError(text)
        return text

    @server.resource(
        "agent-hub://resumes/{id}",
        name="resume",
        description="按编号读取当前用户可访问的简历",
        mime_type="application/json",
    )
    async def resume_resource(id: str, ctx: Context[Any, Any]) -> str:
        _require_user()
        try:
            resume_id = int(id)
        except ValueError:
            raise ResourceNotFoundError(f"简历不存在: {id}") from None
        text, is_error = await call_tool("get_resume", {"resume_id": resume_id})
        if is_error:
            raise ResourceNotFoundError(text)
        return text


def _register_prompts(server: MCPServer[Any]) -> None:
    @server.prompt(
        name="summarize-orders",
        description="总结当前用户的订单；可按 status 过滤（pending/paid/shipped）",
    )
    async def summarize_orders(status: str = "") -> list[UserMessage]:
        _require_user()
        arguments = {"status": status} if status else {}
        text, is_error = await call_tool("list_orders", arguments)
        if is_error:
            raise ValueError(text)
        instruction = "请根据下面的订单数据，按状态总结订单情况并指出值得关注的事项。"
        if status:
            instruction = f"请总结状态为 {status} 的订单，并指出值得关注的事项。"
        return [UserMessage(content=f"{instruction}\n\n订单数据（JSON）：\n{text}")]

    @server.prompt(
        name="improve-resume",
        description="优化简历；可传 resume_id 读取已保存的简历，或直接传 content",
    )
    async def improve_resume(resume_id: str = "", content: str = "") -> list[UserMessage]:
        if not resume_id and not content:
            raise ValueError("resume_id 或 content 至少提供一个")
        if resume_id:
            _require_user()
            try:
                numeric_id = int(resume_id)
            except ValueError:
                raise ValueError(f"resume_id 必须是整数: {resume_id}") from None
            text, is_error = await call_tool("get_resume", {"resume_id": numeric_id})
            if is_error:
                raise ValueError(text)
            payload = json.loads(text)
            content = str(payload.get("content", ""))
        return [
            UserMessage(
                content=(
                    "请优化下面这份简历：保留真实信息，突出与目标岗位相关的成果，"
                    "改写为清晰的要点，并指出可进一步量化的地方。\n\n简历内容：\n"
                    f"{content}"
                )
            )
        ]


def build_mcp_server(
    session_factory: async_sessionmaker[AsyncSession],
) -> MCPServer[Any]:
    server: HubMCPServer = HubMCPServer(
        session_factory,
        name="hub-server",
        version="1.0.0",
        instructions="Agent Hub 的 MCP 服务端：订单与简历工具、用户资源与提示模板。",
        middleware=[_RequestUserMiddleware(session_factory)],
    )
    _register_tools(server)
    _register_resources(server)
    _register_prompts(server)
    return server


@dataclass
class MCPBundle:
    """FastAPI 需要追加的 MCP 路由与 lifespan。"""

    routes: list[Any]
    lifespan: Callable[[], AbstractAsyncContextManager[None]]


def create_mcp_bundle(session_factory: async_sessionmaker[AsyncSession]) -> MCPBundle:
    """构建 MCP 路由与组合 lifespan，供 FastAPI 原生挂载。"""
    server = build_mcp_server(session_factory)

    # host="0.0.0.0" 关闭 SDK 针对 127.0.0.1 的 DNS rebinding 限制：
    # 生产环境经 gateway / Docker 服务名访问，Host 不是 localhost。
    sse_http_app = server.streamable_http_app(
        streamable_http_path=MCP_PATH, stateless_http=False, host="0.0.0.0"
    )
    json_http_app = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=False,
        json_response=True,
        host="0.0.0.0",
    )
    sse_transport_app = server.sse_app(host="0.0.0.0")

    @asynccontextmanager
    async def lifespan() -> AsyncIterator[None]:
        # 三个子 app 各自管理自己的 session manager / transport lifespan；
        # FastAPI 的 lifespan 显式组合它们（Mount 不会自动进入子 app lifespan）。
        async with sse_http_app.router.lifespan_context(sse_http_app):
            async with json_http_app.router.lifespan_context(json_http_app):
                async with sse_transport_app.router.lifespan_context(sse_transport_app):
                    yield

    routes: list[Any] = [
        Route(
            MCP_PATH,
            endpoint=_MCPTransportRouter(sse_http_app, json_http_app),
            methods=["GET", "POST", "DELETE"],
        ),
        *sse_transport_app.routes,
    ]
    return MCPBundle(routes=routes, lifespan=lifespan)
