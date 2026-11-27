"""agent 服务：Flask 工厂 + JWT 透传鉴权。

自己不签发令牌：请求头 Authorization: Bearer <access_token> 原样转发给
项目一 /api/auth/me 验证并取用户信息，无效则 401，项目一不可达则 502。

数据库：PostgreSQL（项目三自己的库），Flask-SQLAlchemy 接管连接与会话，
表结构由 Alembic 管理（agent/agent/alembic/）——启动时只检查
alembic_version 表存在，不存在即 fail fast（提示先执行迁移）。
"""

import os

import requests
from flask import Flask, g, jsonify, request
from sqlalchemy import inspect

from .deepseek import _default_deepseek
from .extensions import db

# 环境变量默认值（见全局约束）
DEFAULT_MCP_CLIENT_URL = "http://127.0.0.1:8002"
DEFAULT_AUTH_SERVER_URL = "http://127.0.0.1:8001"
DEFAULT_DATABASE_URL = "postgresql+psycopg://mcp_demo:mcp_demo@127.0.0.1:5432/mcp_demo_agent"


class AuthError(Exception):
    """请求未通过认证。"""


def verify_user(token: str, auth_url: str) -> dict:
    """拿 access token 向项目一换取用户信息。

    成功返回 {"id", "username", "role"}；令牌无效抛 AuthError；
    项目一不可达抛 requests.RequestException（由调用方决定如何响应）。
    """
    response = requests.get(
        f"{auth_url}/api/auth/me",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10.0,
    )
    if response.status_code != 200:
        raise AuthError(f"项目一拒绝该令牌（HTTP {response.status_code}）")
    return response.json()


def create_app(
    mcp_url: str | None = None,
    auth_url: str | None = None,
    deepseek=None,
) -> Flask:
    app = Flask(__name__)
    app.config["MCP_CLIENT_URL"] = mcp_url or os.environ.get(
        "MCP_CLIENT_URL", DEFAULT_MCP_CLIENT_URL
    )
    app.config["AUTH_SERVER_URL"] = auth_url or os.environ.get(
        "AUTH_SERVER_URL", DEFAULT_AUTH_SERVER_URL
    )
    # deepseek 参数是 duck-typed 的 chat(messages, tools, temperature) 函数，
    # None 时用真 DeepSeek（无 API Key 则在这里 fail fast）
    app.config["DEEPSEEK"] = deepseek or _default_deepseek().chat

    # 项目三自己的库；表结构由 Alembic 管理，这里只连接不建表
    app.config["SQLALCHEMY_DATABASE_URI"] = (
        os.environ.get("AGENT_DATABASE_URL") or DEFAULT_DATABASE_URL
    )
    # 会话时区固定为 UTC，TIMESTAMPTZ 列的读写不受服务器时区影响
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
        "connect_args": {"options": "-c timezone=utc"}
    }
    db.init_app(app)

    # 启动自检：库必须已由 Alembic 迁移（alembic_version 表存在）
    with app.app_context():
        with db.engine.connect() as conn:
            if not inspect(conn).has_table("alembic_version"):
                raise RuntimeError(
                    "agent 数据库尚未初始化：请先执行 "
                    "alembic -c agent/agent/alembic.ini upgrade head"
                )

    @app.before_request
    def _require_token():
        if request.path == "/health":
            return None
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return jsonify({"error": "unauthorized"}), 401
        try:
            g.user = verify_user(header[len("Bearer "):].strip(),
                                 app.config["AUTH_SERVER_URL"])
        except AuthError:
            return jsonify({"error": "unauthorized"}), 401
        except requests.RequestException:
            return jsonify({"error": "auth_unavailable"}), 502
        return None

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    return app
