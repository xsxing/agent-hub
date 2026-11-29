"""Tool Bridge：调用方服务。

自己不做用户体系：请求方带上用户的 access token，这里校验格式后原样转发给Hub Server，
由Hub Server验签并识别用户身份。
"""

import os

from flask import Flask, jsonify, request

from .client import McpCallError, McpClient


def create_app(mcp_url: str | None = None) -> Flask:
    app = Flask(__name__)
    resolved_mcp_url = mcp_url or os.environ.get("HUB_SERVER_MCP_URL", "http://127.0.0.1:8001/mcp")
    client = McpClient(resolved_mcp_url)

    @app.before_request
    def _require_token():
        if request.endpoint == "health":
            return None
        if not request.headers.get("Authorization", "").startswith("Bearer "):
            return jsonify(
                {
                    "error": "unauthorized",
                    "message": "请先登录，并携带请求头 Authorization: Bearer <access_token>",
                }
            ), 401
        return None

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    @app.get("/api/model-config/current")
    def forward_model_config():
        """转发Hub Server的全局模型配置（5 秒内存缓存），agent 经此读取。"""
        from .config_forward import ConfigForwardError, fetch_model_config

        token = request.headers["Authorization"][len("Bearer ") :]
        try:
            return jsonify(fetch_model_config(resolved_mcp_url, token))
        except ConfigForwardError as e:
            message = str(e)
            if message.startswith("unauthorized:"):
                return jsonify({"error": "unauthorized", "message": "令牌无效"}), 401
            return jsonify({"error": "mcp_unavailable", "message": message}), 502

    @app.get("/api/tools")
    def list_tools():
        tools = client.list_tools(request.headers["Authorization"][len("Bearer ") :])
        return jsonify(
            [
                {"name": t.name, "description": t.description, "inputSchema": t.input_schema}
                for t in tools
            ]
        )

    @app.post("/api/tools/<name>/call")
    def call_tool(name: str):
        arguments = request.get_json(silent=True)
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return jsonify({"error": "invalid_request", "message": "请求体必须是 JSON 对象"}), 400
        result = client.call_tool(
            name, arguments, request.headers["Authorization"][len("Bearer ") :]
        )
        body = {"tool": name, "success": not result.is_error}
        if result.is_error:
            body["error"] = result.text
        else:
            body["data"] = result.data if result.data is not None else result.text
        return jsonify(body)

    @app.errorhandler(McpCallError)
    def on_mcp_error(e: McpCallError):
        # 显式记录真实原因（kind + message），否则 gunicorn 默认不带 access log 时
        # 终端只会一片安静，调用方只能看到 502。
        app.logger.warning("MCP 调用失败 [%s]: %s", e.kind, e)
        if e.kind == "auth":
            return jsonify({"error": "unauthorized", "message": str(e)}), 401
        return jsonify({"error": "mcp_unavailable", "message": str(e)}), 502

    return app
