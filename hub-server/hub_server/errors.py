"""REST 错误构造：统一使用 FastAPI ``HTTPException`` 与标准 ``detail`` 形状。

响应体为 ``{"detail": {"code": "<稳定错误码>", "message": "<中文说明>"}}``；
请求体/参数校验失败保持 FastAPI 默认的 422 ``{"detail": [...]}``，不自定义。
MCP 传输层错误仍是 JSON-RPC ``error`` 形状，不使用这里的 helper。
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

WWW_AUTHENTICATE = 'Bearer realm="agent-hub"'


def api_error(
    status_code: int,
    code: str,
    message: str,
    *,
    headers: dict[str, str] | None = None,
) -> HTTPException:
    """构造标准业务错误；保留既有业务码与状态码语义。"""
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message},
        headers=headers,
    )


def unauthorized(message: str = "需要登录") -> HTTPException:
    return api_error(401, "unauthorized", message, headers={"WWW-Authenticate": WWW_AUTHENTICATE})


def forbidden(message: str = "需要管理员权限") -> HTTPException:
    return api_error(403, "forbidden", message)


def invalid_request(message: str, status_code: int = 400) -> HTTPException:
    return api_error(status_code, "invalid_request", message)


def not_found(message: str = "资源不存在") -> HTTPException:
    return api_error(404, "not_found", message)


def upstream_unavailable(message: str) -> HTTPException:
    return api_error(502, "mcp_unavailable", message)


def error_details(exc: HTTPException) -> dict[str, Any]:
    """测试/日志辅助：取出 detail 中的 code/message。"""
    detail: dict[str, Any] = exc.detail if isinstance(exc.detail, dict) else {}
    return {"code": detail.get("code", "http_error"), "message": detail.get("message", "")}
