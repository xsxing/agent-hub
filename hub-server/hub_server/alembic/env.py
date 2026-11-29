"""Alembic 运行环境：从 extensions 拿同一个 db 实例的 metadata。

连接串的取值优先级（从高到低）：
1. ``config.attributes["url"]``——测试通过 conftest 的 ``alembic_upgrade()`` 传入；
2. 命令行 ``-x url=...``；
3. 环境变量 ``HUB_SERVER_DATABASE_URL``；
4. 默认值（本地 compose 的 db 服务）。

这样测试可以为每个用例指定独立的库，容器/本地开发则用环境变量或默认值。
"""

import os

from alembic import context

from hub_server.extensions import db

# 导入全部定义模型的模块，autogenerate 才能看到完整 metadata
from hub_server import models  # noqa: F401

target_metadata = db.metadata

# 与 app.py 保持一致的开发默认值
DEFAULT_URL = "postgresql+psycopg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_hub_hub_server"


def _database_url() -> str:
    attributes_url = context.config.attributes.get("url")
    if attributes_url:
        return attributes_url
    x_arguments = context.get_x_argument(as_dictionary=True)
    if x_arguments.get("url"):
        return x_arguments["url"]
    return os.environ.get("HUB_SERVER_DATABASE_URL") or DEFAULT_URL


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    from sqlalchemy import create_engine

    engine = create_engine(_database_url())

    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()

    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
