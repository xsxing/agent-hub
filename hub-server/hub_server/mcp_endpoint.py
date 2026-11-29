"""旧版 MCP Streamable HTTP 的 Flask 实现（仅 tools，兼容保留）。

生产入口是 ``hub_server.asgi:app``：``hub_server.mcp_app`` 把标准 MCP 路由注册在
Flask fallback 之前，所以 ASGI 的 ``/mcp`` 优先匹配，本 blueprint 不会在部署形态下
被调用。保留下它是为了让 ``hub_server.wsgi:app`` 以及依赖 Flask test client 的
历史测试（``tests/test_mcp_endpoint.py``、``tests/test_integration.py``）继续可用。
"""

import json

from flask import Blueprint, Response, current_app, g, jsonify, request

from .auth import AuthError, user_from_access_token
from .tools import TOOLS, call_tool

SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

# JSON-RPC 预留给服务端自定义错误的区间是 -32000 ~ -32099，这里用 -32001 表示"未认证"
UNAUTHORIZED = -32001

mcp_bp = Blueprint("mcp", __name__)


class _RpcError(Exception):
    """协议层错误，以 JSON-RPC error 返回。"""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _error(request_id, code: int, message: str, data=None) -> dict:
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _dispatch(method: str, params: dict) -> dict:
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "hub-server", "version": "1.0.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        if params.get("cursor"):  # 工具一次列完，带游标的续页返回空
            return {"tools": []}
        return {
            "tools": [
                {
                    "name": name,
                    "description": spec["description"],
                    "inputSchema": spec["inputSchema"],
                }
                for name, spec in TOOLS.items()
            ]
        }
    if method == "tools/call":
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise _RpcError(-32602, "Invalid params: arguments 必须是对象")
        name = params.get("name")
        if not isinstance(name, str):
            raise _RpcError(-32602, "Invalid params: name 必须是字符串")
        text, is_error = call_tool(name, arguments)
        return {"content": [{"type": "text", "text": text}], "isError": is_error}
    raise _RpcError(-32601, "Method not found")


@mcp_bp.before_request
def _require_login():
    header = request.headers.get("Authorization", "")
    try:
        if not header.startswith("Bearer "):
            raise AuthError("缺少 Authorization: Bearer <access_token>")
        g.user = user_from_access_token(header[len("Bearer ") :].strip())
    except AuthError as e:
        # 记一条：令牌无效时终端/日志能看到，而不是只有客户端收到的 401。
        current_app.logger.warning("MCP 认证失败: %s", e)
        # 响应体也写成 JSON-RPC error，MCP 客户端就能直接拿到未通过认证的原因
        response = jsonify(_error(None, UNAUTHORIZED, str(e), {"http_status": 401}))
        response.status_code = 401
        response.headers["WWW-Authenticate"] = 'Bearer realm="agent-hub"'
        return response


@mcp_bp.post("")
def handle_mcp():
    try:
        msg = json.loads(request.get_data(cache=False))
    except ValueError:
        return jsonify(_error(None, -32700, "Parse error")), 400
    if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
        return jsonify(_error(None, -32600, "Invalid Request")), 400
    if "id" not in msg:  # 通知（如 notifications/initialized）不需要回复
        return Response(status=202)

    try:
        body = {
            "jsonrpc": "2.0",
            "id": msg["id"],
            "result": _dispatch(msg["method"], msg.get("params") or {}),
        }
    except _RpcError as e:
        body = _error(msg["id"], e.code, str(e))

    if "application/json" in request.headers.get("Accept", ""):
        return jsonify(body)
    # 客户端只接受 SSE 时，返回单条 message 事件后关闭流
    data = json.dumps(body, ensure_ascii=False)
    return Response(f"event: message\ndata: {data}\n\n", mimetype="text/event-stream")


# 无状态服务端：不支持服务端主动推送，也不需要 DELETE 结束会话
@mcp_bp.route("", methods=["GET", "DELETE"])
def unsupported_methods():
    return Response(status=405)
