"""SQLAlchemy 2.0 异步扩展：声明基类、异步引擎/会话工厂与请求级会话依赖。

- 模型统一继承 :class:`Base`（``DeclarativeBase``），Alembic 用它的 ``metadata``。
- 应用与 Alembic 入口统一使用 ``postgresql+asyncpg://`` 连接串。
- 每个应用实例通过 :func:`build_engine` 得到自己的引擎与会话工厂，测试用例之间
  互不共享连接池；请求级会话通过 FastAPI 依赖 :func:`get_session` 获取。
- 非请求上下文（MCP handler、kb_worker、后台任务）用 ContextVar 取得会话工厂
  （见 :func:`set_session_factory`），或通过 :func:`get_session_factory` 使用
  应用在启动时登记的工厂。
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextvars import ContextVar, Token

from fastapi import Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

# Agent Runtime 自己的库（本地 compose 的 db 服务）
DEFAULT_DATABASE_URL = "postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime"


class Base(DeclarativeBase):
    """所有 ORM 模型的声明基类。"""


def default_database_url() -> str:
    """按环境变量解析应用默认连接串（未配置时回退本地 compose 值）。"""
    return os.environ.get("AGENT_RUNTIME_DATABASE_URL") or DEFAULT_DATABASE_URL


def build_engine(
    url: str, *, pool_pre_ping: bool = True
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """按连接串创建异步引擎与会话工厂。

    会话时区固定为 UTC；``expire_on_commit=False`` 让提交后对象属性仍可读，
    历史记录与事件序列化不需要重新查询（也避免异步上下文的隐式懒加载）。
    """
    engine_options: dict = {"pool_pre_ping": pool_pre_ping}
    if url.startswith("postgresql+asyncpg://"):
        engine_options["connect_args"] = {"server_settings": {"timezone": "UTC"}}
    engine = create_async_engine(url, **engine_options)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, factory


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI 请求级会话依赖：异常回滚，结束后关闭。"""
    factory: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


_session_factory_var: ContextVar[async_sessionmaker[AsyncSession] | None] = ContextVar(
    "agent_runtime_session_factory", default=None
)


def set_session_factory(
    factory: async_sessionmaker[AsyncSession],
) -> Token[async_sessionmaker[AsyncSession] | None]:
    """在非请求上下文（worker、后台任务）中登记当前应用的会话工厂。"""
    return _session_factory_var.set(factory)


def reset_session_factory(
    token: Token[async_sessionmaker[AsyncSession] | None],
) -> None:
    _session_factory_var.reset(token)


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """取得当前上下文的会话工厂；未设置说明调用栈越过了异步边界。"""
    factory = _session_factory_var.get()
    if factory is None:
        raise RuntimeError("当前上下文没有会话工厂，请在请求或 worker 内调用")
    return factory


async def ensure_database_ready(engine: AsyncEngine) -> None:
    """启动自检：库必须已由 Alembic 迁移（存在 alembic_version 表）。"""
    from sqlalchemy import inspect as sa_inspect

    async with engine.connect() as conn:
        ready = await conn.run_sync(
            lambda sync_conn: sa_inspect(sync_conn).has_table("alembic_version")
        )
    if not ready:
        raise RuntimeError(
            "agent 数据库尚未初始化：请先执行 "
            "alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head"
        )
