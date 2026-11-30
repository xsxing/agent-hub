"""一次性初始化 LangGraph checkpointer / Store 表。

用法（部署迁移服务）：
    python -m agent_runtime.setup_langgraph

幂等；业务表仍由 Alembic 管理。
"""

from __future__ import annotations

import asyncio
import os

from .extensions import DEFAULT_DATABASE_URL
from .graph_persistence import GraphPersistence


async def _setup() -> None:
    url = os.environ.get("AGENT_RUNTIME_DATABASE_URL") or DEFAULT_DATABASE_URL
    async with GraphPersistence(url) as graph:
        await graph.setup()


def main() -> None:
    asyncio.run(_setup())


if __name__ == "__main__":
    main()
