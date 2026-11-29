"""Alembic 迁移环境：Agent Runtime（agent）自己的库。

target_metadata 指向 extensions.db 的 metadata；必须导入所有定义模型的模块，
autogenerate 才能看到完整的表结构。

连接串优先级（从高到低）：
1. config.attributes["url"] —— 测试/调用方用 alembic_upgrade() 注入
   （Task 0 约定的机制：cfg.attributes["url"] = url）；
2. 命令行 -x url=<连接串>；
3. 环境变量 AGENT_RUNTIME_DATABASE_URL；
4. 默认值（与 agent_runtime.app 的默认连接串保持一致，复制一份避免循环导入）。
"""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from agent_runtime import models  # noqa: F401  导入即把 ChatSession / Message 注册进 db.metadata
from agent_runtime.knowledge import models as knowledge_models  # noqa: F401  注册知识库相关表
from agent_runtime.skills import models as skill_models  # noqa: F401  注册技能相关表
from agent_runtime.extensions import db

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = db.metadata

DEFAULT_DATABASE_URL = (
    "postgresql+psycopg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_hub_agent_runtime"
)


def _resolve_url() -> str:
    """按模块注释里的优先级解析连接串。"""
    url = config.attributes.get("url")
    if url:
        return url
    url = context.get_x_argument(as_dictionary=True).get("url")
    if url:
        return url
    url = os.environ.get("AGENT_RUNTIME_DATABASE_URL")
    if url:
        return url
    return DEFAULT_DATABASE_URL


def run_migrations_offline() -> None:
    """离线模式：本项目未配置静态 sqlalchemy.url，不支持只生成 SQL 的离线模式。"""
    raise RuntimeError(
        "本项目的迁移不支持离线模式；请在线执行："
        "alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head"
    )


def run_migrations_online() -> None:
    """在线模式：连接目标库执行迁移。"""
    connectable = engine_from_config(
        {"sqlalchemy.url": _resolve_url()},
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
