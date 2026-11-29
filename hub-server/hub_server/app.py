"""Hub Server：MCP 服务端 + 用户系统。"""

import os
import secrets

from flask import Flask, jsonify
from sqlalchemy import create_engine, inspect

from . import (
    orders,  # noqa: F401  导入即注册工具
    resumes,  # noqa: F401  导入即注册工具
)
from .admin import admin_bp
from .auth import auth_bp
from .extensions import db
from .mcp_endpoint import mcp_bp
from .model_config_admin import config_bp

# 与 alembic/env.py 保持一致的开发默认值（本地 compose 的 db 服务）
DEFAULT_DATABASE_URL = "postgresql+psycopg://agent_hub:agent_hub_dev@127.0.0.1:5432/hub_server"


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["MCP_PATH"] = os.environ.get("MCP_PATH", "/mcp")
    app.config["SQLALCHEMY_DATABASE_URI"] = (
        os.environ.get("HUB_SERVER_DATABASE_URL") or DEFAULT_DATABASE_URL
    )
    # 会话时区固定为 UTC，时间列统一按 UTC 存取
    # pool_pre_ping：数据库容器可能在应用运行中被重启，取连接前先探活，
    # 池里的死连接（如重启后的 AdminShutdown）自动重建，避免头几个请求 500
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
        "connect_args": {"options": "-c timezone=utc"},
        "pool_pre_ping": True,
    }

    jwt_secret = os.environ.get("JWT_SECRET")
    if jwt_secret and len(jwt_secret.encode("utf-8")) < 32:
        raise RuntimeError(
            'JWT_SECRET 至少 32 字节，可用 python -c "import secrets; print(secrets.token_hex(32))" 生成'
        )
    if not jwt_secret:
        # 多进程部署时各进程密钥不同，令牌会互不认可，所以生产环境必须显式配置
        app.logger.warning("未设置 JWT_SECRET，本次进程使用随机密钥（重启或换进程后令牌失效）")
        jwt_secret = secrets.token_hex(32)
    app.config["JWT_SECRET"] = jwt_secret

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(config_bp)
    app.register_blueprint(mcp_bp, url_prefix=app.config["MCP_PATH"])

    db.init_app(app)

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    # 启动自检：应用不再自己建表，库必须已经由 Alembic 迁移过
    with app.app_context():
        engine = create_engine(app.config["SQLALCHEMY_DATABASE_URI"])
        try:
            if not inspect(engine).has_table("alembic_version"):
                raise RuntimeError(
                    "数据库还没有迁移（缺 alembic_version 表），请先执行 "
                    "alembic -c hub-server/hub_server/alembic.ini upgrade head"
                )
        finally:
            engine.dispose()
    return app
