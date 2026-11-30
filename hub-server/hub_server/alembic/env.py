"""Alembic 异步运行环境：与扩展共用同一个 ``Base.metadata``。

连接串的取值优先级（从高到低）：
1. ``config.attributes["url"]``——测试通过 conftest 的 ``alembic_upgrade()`` 传入；
2. 命令行 ``-x url=...``；
3. 环境变量 ``HUB_SERVER_DATABASE_URL``；
4. 默认值（本地 compose 的 db 服务）。

连接串统一使用 ``postgresql+asyncpg://``。
"""

import asyncio
import os

from alembic import context

# 导入全部定义模型的模块，autogenerate 才能看到完整 metadata
from hub_server import models  # noqa: F401
from hub_server.extensions import DEFAULT_DATABASE_URL, Base
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

target_metadata = Base.metadata


def _database_url() -> str:
    attributes_url = context.config.attributes.get("url")
    if attributes_url:
        return attributes_url
    x_arguments = context.get_x_argument(as_dictionary=True)
    if x_arguments.get("url"):
        return x_arguments["url"]
    return os.environ.get("HUB_SERVER_DATABASE_URL") or DEFAULT_DATABASE_URL


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def _run_async_migrations() -> None:
    connectable = create_async_engine(
        _database_url(),
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(_run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
