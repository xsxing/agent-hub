"""gunicorn 入口：gunicorn -w 4 mcp_server.wsgi:app"""

from .app import create_app

app = create_app()
