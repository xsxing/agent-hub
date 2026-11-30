"""SQLAlchemy 2.0 异步扩展：声明基类、异步引擎/会话工厂与请求级会话依赖。

- 模型统一继承 :class:`Base`（``DeclarativeBase``），Alembic 用它的 ``metadata``。
- 连接串统一使用 ``postgresql+asyncpg://``，不再做同步驱动名兼容转换。
- 每个应用实例通过 :func:`build_engine` 得到自己的引擎与会话工厂，测试用例之间
  互不共享连接池；请求级会话通过 FastAPI 依赖 :func:`get_session` 获取。
- MCP handler 等非请求上下文用 ContextVar 取得会话工厂（见
  :func:`set_session_factory`），避免把会话跨任务共享。
"""

from __future__ import annotations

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

# 应用与 Alembic 共用的默认值（本地 compose 的 db 服务）
DEFAULT_DATABASE_URL = "postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/hub_server"

_ASYNC_PREFIX = "postgresql+asyncpg://"


class Base(DeclarativeBase):
    """所有 ORM 模型的声明基类。"""


def build_engine(
    url: str, *, pool_pre_ping: bool = True
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """按连接串创建异步引擎与会话工厂。

    会话时区固定为 UTC；``expire_on_commit=False`` 让提交后对象属性仍可读，
    工具结果序列化不需要重新查询。
    """
    engine_options: dict = {"pool_pre_ping": pool_pre_ping}
    if url.startswith(_ASYNC_PREFIX):
        # asyncpg 通过 server_settings 设置会话时区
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
    "hub_server_session_factory", default=None
)


def set_session_factory(
    factory: async_sessionmaker[AsyncSession],
) -> Token[async_sessionmaker[AsyncSession] | None]:
    """在非请求上下文（MCP handler）中登记当前应用的会话工厂。"""
    return _session_factory_var.set(factory)


def reset_session_factory(
    token: Token[async_sessionmaker[AsyncSession] | None],
) -> None:
    _session_factory_var.reset(token)


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """取得当前上下文的会话工厂；未设置说明调用栈越过了异步边界。"""
    factory = _session_factory_var.get()
    if factory is None:
        raise RuntimeError("当前上下文没有会话工厂，请在请求或 MCP handler 内调用")
    return factory
