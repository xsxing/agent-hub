"""Alembic 异步运行环境：Agent Runtime 自己的库。

target_metadata 指向 :class:`agent_runtime.extensions.Base` 的 metadata；必须导入
所有定义模型的模块，autogenerate/check 才能看到完整的表结构。

连接串优先级（从高到低）：
1. config.attributes["url"] —— 测试/调用方用 alembic_upgrade() 注入
   （Task 0 约定的机制：cfg.attributes["url"] = url）；
2. 命令行 -x url=<连接串>；
3. 环境变量 AGENT_RUNTIME_DATABASE_URL；
4. 默认值（与 agent_runtime.extensions.DEFAULT_DATABASE_URL 一致）。

连接串统一使用 ``postgresql+asyncpg://`` 写法。
"""

import asyncio
import os
from logging.config import fileConfig

from agent_runtime import models  # noqa: F401  注册会话/消息/运行/事件/文件表
from agent_runtime.assets import models as asset_models  # noqa: F401  注册用户资产表
from agent_runtime.extensions import DEFAULT_DATABASE_URL, Base
from agent_runtime.knowledge import models as knowledge_models  # noqa: F401  注册知识库表
from agent_runtime.skills import models as skill_models  # noqa: F401  注册技能表
from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _resolve_url() -> str:
    """按模块注释里的优先级解析连接串。"""
    url = config.attributes.get("url")
    if url:
        return url
    url = context.get_x_argument(as_dictionary=True).get("url")
    if url:
        return url
    return os.environ.get("AGENT_RUNTIME_DATABASE_URL") or DEFAULT_DATABASE_URL


def run_migrations_offline() -> None:
    """离线模式：只生成 SQL，不连接数据库。"""
    context.configure(
        url=_resolve_url(),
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
        _resolve_url(),
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    """在线模式：用 asyncpg 异步连接执行迁移。"""
    asyncio.run(_run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
