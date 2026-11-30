#!/usr/bin/env python3
"""清理过期的 agent 运行、事件、FileStore 文件与工作区目录。

用法（仓库根）：
    AGENT_RUNTIME_DATABASE_URL=postgresql+asyncpg://... uv run python scripts/cleanup_agent_data.py

保留天数由 AGENT_RETENTION_DAYS 控制（默认 30）；工作区根目录由
AGENT_WORKSPACE_ROOT 控制。清理只删除早于保留期的数据，未过期会话不受影响。
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import shutil
import sys
from pathlib import Path

# 允许直接从仓库根执行脚本
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent_runtime.extensions import build_engine  # noqa: E402
from agent_runtime.framework.config import Settings  # noqa: E402
from agent_runtime.framework.persistence import purge_older_than  # noqa: E402

DEFAULT_DATABASE_URL = "postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime"


def cleanup_workspaces(root: Path, cutoff: dt.datetime) -> int:
    """删除 mtime 早于 cutoff 的会话工作区目录，返回删除数量。"""
    removed = 0
    if not root.exists():
        return removed
    cutoff_ts = cutoff.timestamp()
    for user_dir in root.iterdir():
        if not user_dir.is_dir():
            continue
        for session_dir in user_dir.iterdir():
            if not session_dir.is_dir():
                continue
            try:
                if session_dir.stat().st_mtime < cutoff_ts:
                    shutil.rmtree(session_dir, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
    return removed


async def _purge(url: str, cutoff: dt.datetime) -> dict[str, int]:
    engine, factory = build_engine(url)
    try:
        async with factory() as session:
            return await purge_older_than(session, cutoff)
    finally:
        await engine.dispose()


def main() -> int:
    settings = Settings.from_env()
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=settings.retention_days)
    url = os.environ.get("AGENT_RUNTIME_DATABASE_URL") or DEFAULT_DATABASE_URL
    result = asyncio.run(_purge(url, cutoff))
    result["workspaces"] = cleanup_workspaces(Path(settings.workspace_root), cutoff)
    result["cutoff"] = cutoff.isoformat()
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
