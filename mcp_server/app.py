"""项目一：MCP 服务端 + 用户系统。"""

import os
import secrets

from flask import Flask, jsonify

from . import orders  # noqa: F401  导入即注册工具
from .auth import auth_bp
from .db import close_db, init_db
from .mcp_endpoint import mcp_bp


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["MCP_PATH"] = os.environ.get("MCP_PATH", "/mcp")
    # 数据库默认放在项目根目录的 instance/ 下，可用环境变量 DATABASE 覆盖
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    app.config["DATABASE"] = os.environ.get("DATABASE") or os.path.join(project_root, "instance", "mcp_demo.db")

    jwt_secret = os.environ.get("JWT_SECRET")
    if jwt_secret and len(jwt_secret.encode("utf-8")) < 32:
        raise RuntimeError("JWT_SECRET 至少 32 字节，可用 python -c \"import secrets; print(secrets.token_hex(32))\" 生成")
    if not jwt_secret:
        # 多进程部署时各进程密钥不同，令牌会互不认可，所以生产环境必须显式配置
        app.logger.warning("未设置 JWT_SECRET，本次进程使用随机密钥（重启或换进程后令牌失效）")
        jwt_secret = secrets.token_hex(32)
    app.config["JWT_SECRET"] = jwt_secret

    app.register_blueprint(auth_bp)
    app.register_blueprint(mcp_bp, url_prefix=app.config["MCP_PATH"])
    app.teardown_appcontext(close_db)

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    os.makedirs(os.path.dirname(app.config["DATABASE"]) or ".", exist_ok=True)
    with app.app_context():
        init_db()
    return app
