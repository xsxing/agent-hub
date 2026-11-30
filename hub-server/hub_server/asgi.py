"""uvicorn 入口：uvicorn hub_server.asgi:app --host 0.0.0.0 --port 8000

同一个 FastAPI/ASGI 进程同时提供：
- MCP：/mcp（Streamable HTTP）、/sse + /messages/（SSE）
- REST：/api、/health，以及 /docs、/openapi.json
"""

from .app import create_app

app = create_app()
