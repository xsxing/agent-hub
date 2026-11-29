"""标准 MCP 服务端（官方 SDK）：Streamable HTTP、SSE、tools/resources/prompts。

进程模型：

- Starlette 顶层路由按顺序匹配 ``/mcp``、``/sse``、``/messages/``，其余请求回落到
  由 :class:`a2wsgi.WSGIMiddleware` 包装的现有 Flask 应用（``/api``、``/health``）。
- 鉴权在 ASGI 层完成：MCP 路径必须携带 ``Authorization: Bearer <access_token>``，
  在 Flask app context 中调用 :func:`hub_server.auth.user_from_access_token`，成功后把
  用户信息写入 ASGI ``scope["state"]``；失败直接返回 401（JSON-RPC error + 协议头），
  不进入 MCP 协议处理，日志只记录失败原因，不记录令牌。
- MCP 的 ``ServerMiddleware`` 在每个请求内把当前用户放进 ContextVar，并给 handler 提供
  Flask app context / ``g.user``。resources/prompts/tools 都通过
  :func:`asyncio.to_thread` 调用现有同步业务代码，避免阻塞事件循环。

保留 Flask 的旧 ``/mcp`` blueprint（``hub_server.mcp_endpoint``）用于兼容既有单元测试与
非 ASGI 入口；生产由 ``hub_server.asgi:app`` 提供服务，本模块的 ``/mcp`` 路由先于 Flask
fallback 匹配，因此实际请求永远不会落到旧实现。
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any, cast

from a2wsgi import WSGIMiddleware
from flask import Flask, g
from mcp.server.context import HandlerResult, ServerRequestContext
from mcp.server.mcpserver import Context, MCPServer, UserMessage
from mcp.server.mcpserver.exceptions import ResourceNotFoundError
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolResult, TextContent
from mcp_types import Resource as MCPResource
from sqlalchemy import select
from starlette.applications import Starlette
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import orders as _orders  # noqa: F401  导入即注册工具
from . import resumes as _resumes  # noqa: F401  导入即注册工具
from .auth import AuthError, user_from_access_token
from .extensions import db
from .models import Order, Resume, User
from .tools import TOOLS, call_tool

logger = logging.getLogger(__name__)

# 与旧 Flask /mcp 实现保持一致的未认证错误码（JSON-RPC 服务端自定义区间）
UNAUTHORIZED = -32001
WWW_AUTHENTICATE = 'Bearer realm="agent-hub"'

# 当前 MCP 请求的用户 id。由 MCP ServerMiddleware 在每条消息处理期间设置，
# 供 tools/resources/prompts 以及静态 resource 读取（静态 resource 拿不到 Context）。
_user_id_var: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "hub_server_mcp_user_id", default=None
)


def _mcp_path(path: str) -> bool:
    return path == "/mcp" or path == "/sse" or path in ("/messages", "/messages/")


def _is_mcp_path(path: str) -> bool:
    return _mcp_path(path) or path.startswith("/messages/")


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

    非 MCP 路径（``/api``、``/health`` 等）原样放行，由 Flask 自己处理鉴权。
    """

    def __init__(self, app: ASGIApp, flask_app: Flask):
        self.app = app
        self.flask_app = flask_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _is_mcp_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return

        header = _header(scope, b"authorization")
        try:
            if not header.startswith("Bearer "):
                raise AuthError("缺少 Authorization: Bearer <access_token>")
            token = header[len("Bearer ") :].strip()
            user = await asyncio.to_thread(self._user_from_token, token)
        except AuthError as exc:
            # 只记录原因（异常类型/说明），绝不记录令牌本身
            logger.warning("MCP 认证失败: %s", exc)
            body = _jsonrpc_unauthorized(str(exc))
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

        scope.setdefault("state", {})["user"] = user
        await self.app(scope, receive, send)

    def _user_from_token(self, token: str) -> dict[str, Any]:
        with self.flask_app.app_context():
            user = user_from_access_token(token)
            return {"id": user.id, "username": user.username, "role": user.role}


class _RequestUserMiddleware:
    """MCP 请求级中间件：把 ASGI state 中的用户放到 ContextVar。

    静态 resource 无法注入 ``Context``，但会在同一任务的 handler 内执行；在该中间件
    的 ``call_next`` 作用域内设置 ContextVar 就能让它们读到当前用户，且每个请求独立，
    不会把某个会话创建者的身份泄漏给后续请求。
    """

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
        token = _user_id_var.set(int(user["id"]))
        try:
            return await call_next(ctx)
        finally:
            _user_id_var.reset(token)


def _require_user_id() -> int:
    user_id = _user_id_var.get()
    if user_id is None:
        raise MCPError(code=UNAUTHORIZED, message="需要登录")
    return user_id


def _progress_token(ctx: Context[Any, Any]) -> str | int | None:
    """读取 ``params._meta.progressToken``；没有 token 时返回 None。"""
    meta = ctx.request_context.meta
    if not meta:
        return None
    token = meta.get("progress_token")
    if isinstance(token, bool):  # bool 是 int 的子类，协议不接受
        return None
    return token if isinstance(token, int | str) else None


# ---------- 在 Flask app context 中执行同步业务代码 ----------


def _with_user(flask_app: Flask, user_id: int) -> Any:
    """在调用线程中打开 Flask app context，并返回可直接执行的上下文管理器。"""
    return _AppUserContext(flask_app, user_id)


class _AppUserContext:
    def __init__(self, flask_app: Flask, user_id: int):
        self.flask_app = flask_app
        self.user_id = user_id

    def __enter__(self) -> User:
        self._ctx = self.flask_app.app_context()
        self._ctx.__enter__()
        user = db.session.get(User, self.user_id)
        if user is None:
            self._ctx.__exit__(None, None, None)
            raise AuthError("用户不存在")
        g.user = user
        return user

    def __exit__(self, *exc: Any) -> None:
        self._ctx.__exit__(*exc)


def _call_tool_as_user(
    flask_app: Flask, user_id: int, name: str, arguments: dict[str, Any]
) -> tuple[str, bool]:
    with _with_user(flask_app, user_id):
        return call_tool(name, arguments)


def _call_tool_text(flask_app: Flask, user_id: int, name: str, arguments: dict[str, Any]) -> str:
    text, is_error = _call_tool_as_user(flask_app, user_id, name, arguments)
    if is_error:
        raise ResourceNotFoundError(text)
    return text


def _users_me_text(flask_app: Flask, user_id: int) -> str:
    with _with_user(flask_app, user_id) as user:
        return json.dumps(
            {"id": user.id, "username": user.username, "role": user.role}, ensure_ascii=False
        )


def _user_resources(flask_app: Flask, user_id: int) -> list[MCPResource]:
    with _with_user(flask_app, user_id) as user:
        order_ids = db.session.scalars(
            select(Order.id).where(Order.owner_id == user.id).order_by(Order.id)
        ).all()
        resume_ids = db.session.scalars(
            select(Resume.id).where(Resume.user_id == user.id).order_by(Resume.id)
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
    flask_app: Flask, name: str, spec: Mapping[str, Any]
) -> Callable[..., Awaitable[CallToolResult]]:
    """把同步 ``call_tool`` 包装成 SDK 工具函数，保留原参数签名与结果形状。"""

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
        user_id = _require_user_id()
        report = _progress_token(ctx) is not None
        if report:
            await ctx.report_progress(0, total=1, message="开始执行")
        try:
            text, is_error = await asyncio.to_thread(
                _call_tool_as_user, flask_app, user_id, name, raw_arguments(ctx, arguments)
            )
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
    """按 ``Accept`` 在 JSON 响应模式与 SSE 响应模式之间选择。

    SDK 的默认 Streamable HTTP 响应是 SSE，并且要求客户端同时接受 JSON 与 SSE；
    为了满足“只接受 application/json / 只接受 text/event-stream 也能用”的契约，
    这里为 ``/mcp`` 准备两个独立的 session manager：

    - 只接受 JSON → ``json_response=True`` 的 app，直接返回 JSON；
    - 其余情况 → 默认 SSE app；若客户端没声明 JSON，则补上 ``application/json``。
    """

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

    def __init__(self, flask_app: Flask, **kwargs: Any):
        super().__init__(**kwargs)
        self.flask_app = flask_app

    async def list_resources(self) -> list[MCPResource]:
        resources = list(await super().list_resources())
        user_id = _user_id_var.get()
        if user_id is not None:
            resources.extend(await asyncio.to_thread(_user_resources, self.flask_app, user_id))
        return resources


def _register_tools(server: MCPServer[Any], flask_app: Flask) -> None:
    for name, spec in TOOLS.items():
        wrapper = _make_tool_wrapper(flask_app, name, spec)
        server.add_tool(
            wrapper,
            name=name,
            description=str(spec["description"]),
            structured_output=False,
        )
        registered = server._tool_manager.get_tool(name)  # noqa: SLF001 - SDK 无自定义 schema API
        if registered is not None:
            registered.parameters = dict(spec["inputSchema"])


def _register_resources(server: MCPServer[Any], flask_app: Flask) -> None:
    @server.resource(
        "agent-hub://health",
        name="health",
        description="Hub Server 健康状态与已注册工具数量",
        mime_type="application/json",
    )
    async def health_resource() -> str:
        return await asyncio.to_thread(_health_text)

    @server.resource(
        "agent-hub://users/me",
        name="users/me",
        description="当前登录用户的 id、用户名与角色",
        mime_type="application/json",
    )
    async def users_me_resource() -> str:
        user_id = _require_user_id()
        return await asyncio.to_thread(_users_me_text, flask_app, user_id)

    @server.resource(
        "agent-hub://orders/{id}",
        name="order",
        description="按编号读取当前用户可访问的订单",
        mime_type="application/json",
    )
    async def order_resource(id: str, ctx: Context[Any, Any]) -> str:
        user_id = _require_user_id()
        try:
            order_id = int(id)
        except ValueError:
            raise ResourceNotFoundError(f"订单不存在: {id}") from None
        return await asyncio.to_thread(
            _call_tool_text, flask_app, user_id, "query_order", {"order_id": order_id}
        )

    @server.resource(
        "agent-hub://resumes/{id}",
        name="resume",
        description="按编号读取当前用户可访问的简历",
        mime_type="application/json",
    )
    async def resume_resource(id: str, ctx: Context[Any, Any]) -> str:
        user_id = _require_user_id()
        try:
            resume_id = int(id)
        except ValueError:
            raise ResourceNotFoundError(f"简历不存在: {id}") from None
        return await asyncio.to_thread(
            _call_tool_text, flask_app, user_id, "get_resume", {"resume_id": resume_id}
        )


def _register_prompts(server: MCPServer[Any], flask_app: Flask) -> None:
    @server.prompt(
        name="summarize-orders",
        description="总结当前用户的订单；可按 status 过滤（pending/paid/shipped）",
    )
    async def summarize_orders(status: str = "") -> list[UserMessage]:
        user_id = _require_user_id()
        arguments = {"status": status} if status else {}
        text, is_error = await asyncio.to_thread(
            _call_tool_as_user, flask_app, user_id, "list_orders", arguments
        )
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
            user_id = _require_user_id()
            try:
                numeric_id = int(resume_id)
            except ValueError:
                raise ValueError(f"resume_id 必须是整数: {resume_id}") from None
            text, is_error = await asyncio.to_thread(
                _call_tool_as_user,
                flask_app,
                user_id,
                "get_resume",
                {"resume_id": numeric_id},
            )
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


def build_mcp_server(flask_app: Flask) -> MCPServer[Any]:
    server: HubMCPServer = HubMCPServer(
        flask_app,
        name="hub-server",
        version="1.0.0",
        instructions="Agent Hub 的 MCP 服务端：订单与简历工具、用户资源与提示模板。",
        middleware=[_RequestUserMiddleware()],
    )
    _register_tools(server, flask_app)
    _register_resources(server, flask_app)
    _register_prompts(server, flask_app)
    return server


def create_asgi_app(flask_app: Flask) -> ASGIApp:
    """构建顶层 ASGI 应用：MCP 路由优先，Flask 作为最后兜底。"""
    server = build_mcp_server(flask_app)

    # host="0.0.0.0" 关闭 SDK 针对 127.0.0.1 的 DNS rebinding 限制：
    # 生产环境经 gateway / Docker 服务名访问，Host 不是 localhost。
    sse_http_app = server.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=False, host="0.0.0.0"
    )
    json_http_app = server.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=False, json_response=True, host="0.0.0.0"
    )
    sse_transport_app = server.sse_app(host="0.0.0.0")

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        # 三个子 app 各自管理自己的 session manager / transport lifespan；
        # Starlette 的 Mount 不会自动进入子 app 的 lifespan，这里显式组合。
        async with sse_http_app.router.lifespan_context(sse_http_app):
            async with json_http_app.router.lifespan_context(json_http_app):
                async with sse_transport_app.router.lifespan_context(sse_transport_app):
                    yield

    routes: list[Any] = [
        Route(
            "/mcp",
            endpoint=_MCPTransportRouter(sse_http_app, json_http_app),
            methods=["GET", "POST", "DELETE"],
        ),
        *sse_transport_app.routes,
        Mount("/", app=cast(ASGIApp, WSGIMiddleware(cast(Any, flask_app)))),
    ]
    starlette_app = Starlette(routes=list(routes), lifespan=lifespan)
    return MCPBearerAuth(starlette_app, flask_app)
