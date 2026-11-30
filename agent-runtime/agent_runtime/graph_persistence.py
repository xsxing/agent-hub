"""LangGraph 的 Postgres checkpointer / Store 生命周期。

业务 ORM 使用 asyncpg；LangGraph 的 Postgres saver/store 使用 psycopg，因此这里
把 ``postgresql+asyncpg://`` 连接串转换为 psycopg 可用的 ``postgresql://``。
"""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore


def langgraph_dsn(url: str) -> str:
    """把 SQLAlchemy 异步连接串转换为 LangGraph/psycopg 使用的 DSN。"""
    for prefix in ("postgresql+asyncpg://", "postgresql+psycopg://", "postgresql+psycopg2://"):
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix) :]
    return url


class GraphPersistence:
    """持有 saver 与 store 的异步上下文，供 FastAPI lifespan 使用。"""

    def __init__(self, database_url: str, *, store_index: Any | None = None):
        self._dsn = langgraph_dsn(database_url)
        self._store_index = store_index
        self._stack = AsyncExitStack()
        self.saver: AsyncPostgresSaver | None = None
        self.store: AsyncPostgresStore | None = None

    async def __aenter__(self) -> GraphPersistence:
        self.saver = await self._stack.enter_async_context(
            AsyncPostgresSaver.from_conn_string(self._dsn)
        )
        self.store = await self._stack.enter_async_context(
            AsyncPostgresStore.from_conn_string(self._dsn, index=self._store_index)
        )
        return self

    async def setup(self) -> None:
        """幂等创建 LangGraph 自有表；由部署迁移或启动自检调用。"""
        if self.saver is None or self.store is None:
            raise RuntimeError("GraphPersistence 尚未启动")
        await self.saver.setup()
        await self.store.setup()

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self._stack.aclose()
        self.saver = None
        self.store = None
