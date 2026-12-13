"""Tool Bridge：调用 MCP 工具的服务（FastAPI/ASGI）。

自己不做用户体系：请求方带上用户的 access token，这里校验格式后原样转发给Hub Server，
由Hub Server验签并识别用户身份。

错误响应遵循 FastAPI 标准形状：业务错误统一为
``{"detail": {"code": "<稳定错误码>", "message": "<中文说明>"}}``，请求校验失败保留
FastAPI 默认的 422 ``{"detail": [...]}``。
"""

from __future__ import annotations

import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .client import McpCallError, McpClient
from .config_forward import ConfigForwardError, fetch_model_config

logger = logging.getLogger(__name__)

_BEARER_MESSAGE = "请先登录，并携带请求头 Authorization: Bearer <access_token>"

bearer_scheme = HTTPBearer(auto_error=False)


def _is_json_content_type(request: Request) -> bool:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    return content_type == "application/json" or content_type.endswith("+json")


async def _read_arguments(request: Request) -> dict[str, Any]:
    """保持旧版请求体解析语义。

    非 JSON 类型、空体与非法 JSON 都按空参数处理；合法 JSON 但不是对象则返回 400。
    """
    if not _is_json_content_type(request):
        return {}
    raw = await request.body()
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_request", "message": "请求体必须是 JSON 对象"},
        )
    return parsed


async def _require_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> str:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(
            status_code=401,
            detail={"code": "unauthorized", "message": _BEARER_MESSAGE},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return credentials.credentials


def _mcp_http_error(exc: McpCallError) -> HTTPException:
    # 显式记录真实原因（kind + message），否则访问日志缺失时调用方只能看到 502。
    logger.warning("MCP 调用失败 [%s]: %s", exc.kind, exc)
    if exc.kind == "auth":
        return HTTPException(
            status_code=401,
            detail={"code": "unauthorized", "message": str(exc)},
        )
    if exc.kind == "busy":
        return HTTPException(
            status_code=503,
            detail={"code": "mcp_pool_busy", "message": str(exc)},
        )
    return HTTPException(
        status_code=502,
        detail={"code": "mcp_unavailable", "message": str(exc)},
    )


Token = Annotated[str, Depends(_require_token)]


def create_app(
    mcp_url: str | None = None,
    config_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    resolved_mcp_url = mcp_url or os.environ.get("HUB_SERVER_MCP_URL", "http://127.0.0.1:8001/mcp")
    client = McpClient(resolved_mcp_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        owned_client: httpx.AsyncClient | None = None
        if app.state.config_client is None:
            owned_client = httpx.AsyncClient(timeout=5.0, trust_env=False)
            app.state.config_client = owned_client
        try:
            yield
        finally:
            if owned_client is not None:
                await owned_client.aclose()
            await client.aclose()

    app = FastAPI(title="Tool Bridge", version="0.1.0", lifespan=lifespan)
    app.state.mcp_client = client
    app.state.config_client = config_client
    app.state.mcp_url = resolved_mcp_url

    api = APIRouter(prefix="/api")

    @app.get("/health")
    async def health(request: Request) -> dict[str, Any]:
        return {"status": "ok", "pool": request.app.state.mcp_client.snapshot()}

    @api.get("/model-config/current")
    async def forward_model_config(request: Request, token: Token) -> Any:
        """转发Hub Server的全局模型配置（5 秒内存缓存），agent 经此读取。"""
        try:
            return await fetch_model_config(
                resolved_mcp_url,
                token,
                client=request.app.state.config_client,
            )
        except ConfigForwardError as exc:
            message = str(exc)
            if message.startswith("unauthorized:"):
                raise HTTPException(
                    status_code=401,
                    detail={"code": "unauthorized", "message": "令牌无效"},
                ) from None
            raise HTTPException(
                status_code=502,
                detail={"code": "mcp_unavailable", "message": message},
            ) from None

    @api.get("/tools")
    async def list_tools(token: Token) -> list[dict[str, Any]]:
        try:
            tools = await client.alist_tools(token)
        except McpCallError as exc:
            raise _mcp_http_error(exc) from None
        return [
            {"name": t.name, "description": t.description, "inputSchema": t.input_schema}
            for t in tools
        ]

    @api.post("/tools/{name}/call")
    async def call_tool(name: str, request: Request, token: Token) -> dict[str, Any]:
        arguments = await _read_arguments(request)
        try:
            result = await client.acall_tool(name, arguments, token)
        except McpCallError as exc:
            raise _mcp_http_error(exc) from None
        body: dict[str, Any] = {"tool": name, "success": not result.is_error}
        if result.is_error:
            body["error"] = result.text
        else:
            body["data"] = result.data if result.data is not None else result.text
        return body

    app.include_router(api)

    return app


app = create_app()
