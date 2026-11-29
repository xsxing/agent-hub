"""gunicorn 入口：gunicorn -w 4 tool_bridge.wsgi:app"""

from .app import create_app

app = create_app()
