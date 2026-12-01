#!/usr/bin/env python3
"""清理过期 agent 数据与工作区残留。

用法（仓库根）::

    AGENT_RUNTIME_DATABASE_URL=postgresql+asyncpg://... \
        uv run python scripts/cleanup_agent_data.py [--dry-run]

保留天数由 ``AGENT_RETENTION_DAYS`` 控制（默认 30）；工作区根目录由
``AGENT_WORKSPACE_ROOT`` 控制。规则（spec agent-persistence / design D6）：

- 仍存在于 ``workspaces`` 表的工作区目录**永不删除**，无论 mtime 多旧；
- 只删除已不存在工作区的孤儿目录 ``<root>/<user>/workspaces/<id>``；
- 只删除早于保留期且会话已不存在的按会话目录（过期会话数据）；
- 数据库中的过期运行/事件/FileStore 文件仍由 ``purge_older_than`` 处理。

``--dry-run`` 只报告将删除的路径，不修改文件系统。
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

# 允许直接从仓库根执行脚本
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent_runtime.extensions import build_engine  # noqa: E402
from agent_runtime.framework.config import Settings  # noqa: E402
from agent_runtime.framework.persistence import purge_older_than  # noqa: E402
from agent_runtime.models import ChatSession, Workspace  # noqa: E402
from sqlalchemy import select  # noqa: E402

DEFAULT_DATABASE_URL = "postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime"


def _is_real_dir(path: Path) -> bool:
    try:
        return path.is_dir() and not path.is_symlink()
    except OSError:
        return False


def cleanup_workspaces(
    root: Path,
    cutoff: dt.datetime,
    *,
    workspace_ids: set[tuple[int, str]] | None = None,
    session_ids: set[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """清理工作区残留；返回计数与被删除/计划删除的路径。

    ``workspace_ids`` / ``session_ids`` 来自数据库快照：仍存在的对象永远不会被
    删除。为 None 时保守地不删除对应类别（无法确认孤儿身份）。
    """
    report: dict[str, Any] = {
        "workspaces_removed": 0,
        "sessions_removed": 0,
        "removed": [],
    }
    if not _is_real_dir(root):
        return report
    cutoff_ts = cutoff.timestamp()

    def _old(path: Path) -> bool:
        try:
            return path.stat().st_mtime < cutoff_ts
        except OSError:
            return False

    def _remove(path: Path) -> None:
        if dry_run:
            report["removed"].append(str(path))
            return
        shutil.rmtree(path, ignore_errors=True)
        report["removed"].append(str(path))

    for user_dir in root.iterdir():
        if not _is_real_dir(user_dir):
            continue
        try:
            user_id = int(user_dir.name)
        except ValueError:
            continue

        workspaces_dir = user_dir / "workspaces"
        if _is_real_dir(workspaces_dir) and workspace_ids is not None:
            for workspace_dir in workspaces_dir.iterdir():
                if not _is_real_dir(workspace_dir):
                    continue
                if (user_id, workspace_dir.name) in workspace_ids:
                    # 仍存在的用户工作区：无论多旧都保留。
                    continue
                if not _old(workspace_dir):
                    continue
                _remove(workspace_dir)
                report["workspaces_removed"] += 1

        # 非工作区目录是按会话目录（旧布局）；只有会话已不存在且过期才清理。
        if session_ids is not None:
            for entry in user_dir.iterdir():
                if entry.name == "workspaces" or not _is_real_dir(entry):
                    continue
                if entry.name in session_ids:
                    continue
                if not _old(entry):
                    continue
                _remove(entry)
                report["sessions_removed"] += 1

    return report


async def _run(url: str, cutoff: dt.datetime) -> dict[str, Any]:
    engine, factory = build_engine(url)
    try:
        async with factory() as session:
            purge = await purge_older_than(session, cutoff)
            workspaces = {
                (int(user_id), str(workspace_id))
                for user_id, workspace_id in (
                    await session.execute(select(Workspace.user_id, Workspace.id))
                ).all()
            }
            sessions = set((await session.scalars(select(ChatSession.session_id))).all())
    finally:
        await engine.dispose()
    return {"purge": purge, "workspace_ids": workspaces, "session_ids": sessions}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清理过期 agent 数据与工作区残留")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只报告将删除的路径，不修改文件系统或数据库",
    )
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=settings.retention_days)
    url = os.environ.get("AGENT_RUNTIME_DATABASE_URL") or DEFAULT_DATABASE_URL
    snapshot = asyncio.run(_run(url, cutoff))
    purge = snapshot["purge"] if not args.dry_run else {key: 0 for key in snapshot["purge"]}
    files = cleanup_workspaces(
        Path(settings.workspace_root),
        cutoff,
        workspace_ids=snapshot["workspace_ids"],
        session_ids=snapshot["session_ids"],
        dry_run=args.dry_run,
    )
    result = {
        "dry_run": bool(args.dry_run),
        "cutoff": cutoff.isoformat(),
        **purge,
        "workspaces_removed": files["workspaces_removed"],
        "sessions_removed": files["sessions_removed"],
        "removed": files["removed"],
    }
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
