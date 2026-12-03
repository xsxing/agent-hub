"""Hub Server：FastAPI 应用工厂 + lifespan 启动自检 + MCP 原生挂载。"""

from __future__ import annotations

import logging
import os
import secrets
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import inspect

from . import orders, resumes  # noqa: F401  导入即注册工具
from .admin import router as admin_router
from .auth import router as auth_router
from .extensions import DEFAULT_DATABASE_URL, build_engine
from .internal import router as internal_router
from .mcp_app import MCPBearerAuth, create_mcp_bundle
from .model_config_admin import router as model_config_router
from .settings import configure_jwt_secret

logger = logging.getLogger(__name__)


async def _ensure_migrated(engine) -> None:
    """启动自检：应用不再自己建表，库必须已经由 Alembic 迁移过。"""
    async with engine.connect() as connection:
        has_version = await connection.run_sync(
            lambda sync_connection: inspect(sync_connection).has_table("alembic_version")
        )
    if not has_version:
        raise RuntimeError(
            "数据库还没有迁移（缺 alembic_version 表），请先执行 "
            "alembic -c hub-server/hub_server/alembic.ini upgrade head"
        )


def _resolve_jwt_secret() -> str:
    jwt_secret = os.environ.get("JWT_SECRET")
    if jwt_secret and len(jwt_secret.encode("utf-8")) < 32:
        raise RuntimeError(
            'JWT_SECRET 至少 32 字节，可用 python -c "import secrets; print(secrets.token_hex(32))" 生成'
        )
    if not jwt_secret:
        # 多进程部署时各进程密钥不同，令牌会互不认可，所以生产环境必须显式配置
        logger.warning("未设置 JWT_SECRET，本次进程使用随机密钥（重启或换进程后令牌失效）")
        jwt_secret = secrets.token_hex(32)
    return jwt_secret


def create_app() -> FastAPI:
    """创建 FastAPI 应用；测试可注入环境变量后重复调用。"""
    database_url = os.environ.get("HUB_SERVER_DATABASE_URL") or DEFAULT_DATABASE_URL
    engine, sessionmaker = build_engine(database_url)
    configure_jwt_secret(_resolve_jwt_secret())

    mcp = create_mcp_bundle(sessionmaker)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # 启动自检失败则拒绝启动（uvicorn 不会开始监听端口）
        await _ensure_migrated(engine)
        app.state.http_client = httpx.AsyncClient()
        try:
            async with mcp.lifespan():
                yield
        finally:
            await app.state.http_client.aclose()
            await engine.dispose()

    app = FastAPI(
        title="Agent Hub - Hub Server",
        version="1.0.0",
        description="用户系统、MCP 工具服务端与全局模型配置",
        lifespan=lifespan,
    )
    app.state.engine = engine
    app.state.sessionmaker = sessionmaker
    app.state.database_url = database_url

    # 浏览器端经 gateway 访问；Bearer 鉴权不走 cookie，因此允许任意来源。
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(MCPBearerAuth, session_factory=sessionmaker)

    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(model_config_router)
    # 内部接口前缀不是 /api，gateway 不会暴露给外部客户端
    app.include_router(internal_router)

    # MCP 传输路由（/mcp、/sse、/messages/）直接追加到 FastAPI 路由表。
    app.router.routes.extend(mcp.routes)

    @app.get("/health", tags=["health"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app
