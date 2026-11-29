"""uvicorn 入口：uvicorn hub_server.asgi:app --host 0.0.0.0 --port 8000

同一个进程同时提供：
- MCP：/mcp（Streamable HTTP）、/sse + /messages/（SSE）
- 现有 Flask 应用：/api、/health（通过 a2wsgi 适配）
"""

from .app import create_app
from .mcp_app import create_asgi_app

flask_app = create_app()
app = create_asgi_app(flask_app)
