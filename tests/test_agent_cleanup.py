"""过期数据清理：只删除保留期外的运行/事件/文件，并保留仍存在的工作区目录。"""

import datetime as dt
import os
from pathlib import Path

from agent_runtime.framework.models import UserMessageEvent
from agent_runtime.framework.persistence import (
    DbFileStore,
    EventStore,
    RunStore,
    purge_older_than,
)
from agent_runtime.history import create_session
from agent_runtime.models import AgentEvent, AgentFile, AgentRun
from sqlalchemy import select, update

from scripts.cleanup_agent_data import cleanup_workspaces


async def _create_session(db, user_id, kind="chat"):
    """测试辅助：先确保默认工作区，再创建归属它的会话。"""
    from agent_runtime.workspaces.service import ensure_default_workspace_id

    workspace_id = await ensure_default_workspace_id(user_id, db)
    return await create_session(user_id, kind, workspace_id, session=db)


def _old() -> dt.datetime:
    return dt.datetime.now(dt.UTC) - dt.timedelta(days=60)


async def test_start_recovers_stale_running(agent_db):
    sid = await _create_session(agent_db, 1, "chat")
    old_run = await RunStore(agent_db).start(sid, "chat")
    await agent_db.execute(update(AgentRun).where(AgentRun.id == old_run).values(started_at=_old()))
    await agent_db.commit()

    new_run = await RunStore(agent_db).start(sid, "chat")
    assert new_run != old_run
    old = await agent_db.get(AgentRun, old_run)
    assert old.status == "error"
    assert old.finished_at is not None


async def test_purge_older_than_deletes_expired_only(agent_db):
    old_sid = await _create_session(agent_db, 1, "chat")
    old_run = await RunStore(agent_db).start(old_sid, "chat")
    await EventStore(agent_db).append(
        UserMessageEvent(session_id=old_sid, run_id=old_run, agent="chat", content="旧消息")
    )
    await DbFileStore(agent_db).write(old_sid, "old.txt", b"old", "text/plain")
    await agent_db.execute(
        update(AgentRun).where(AgentRun.id == old_run).values(started_at=_old(), finished_at=_old())
    )
    await agent_db.execute(
        update(AgentFile).where(AgentFile.session_id == old_sid).values(updated_at=_old())
    )
    await agent_db.commit()

    fresh_sid = await _create_session(agent_db, 1, "chat")
    fresh_run = await RunStore(agent_db).start(fresh_sid, "chat")
    await EventStore(agent_db).append(
        UserMessageEvent(session_id=fresh_sid, run_id=fresh_run, agent="chat", content="新消息")
    )
    await DbFileStore(agent_db).write(fresh_sid, "fresh.txt", b"fresh")

    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=30)
    result = await purge_older_than(agent_db, cutoff)

    assert result == {"runs": 1, "events": 1, "files": 1}
    assert await agent_db.scalar(select(AgentRun).where(AgentRun.id == old_run)) is None
    assert await agent_db.scalar(select(AgentEvent).where(AgentEvent.run_id == old_run)) is None
    assert await agent_db.scalar(select(AgentFile).where(AgentFile.session_id == old_sid)) is None

    assert await agent_db.scalar(select(AgentRun).where(AgentRun.id == fresh_run)) is not None
    assert (
        await agent_db.scalar(select(AgentEvent).where(AgentEvent.run_id == fresh_run)) is not None
    )
    assert await DbFileStore(agent_db).read(fresh_sid, "fresh.txt") == b"fresh"


def _make_old_dir(path: Path, cutoff: dt.datetime) -> Path:
    path.mkdir(parents=True)
    (path / "file.txt").write_text("data")
    old = (cutoff - dt.timedelta(days=1)).timestamp()
    os.utime(path, (old, old))
    return path


def test_cleanup_keeps_existing_workspace_dirs(tmp_path):
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=30)
    existing = _make_old_dir(tmp_path / "1" / "workspaces" / "w-default", cutoff)
    orphan = _make_old_dir(tmp_path / "1" / "workspaces" / "w-orphan", cutoff)

    report = cleanup_workspaces(
        tmp_path,
        cutoff,
        workspace_ids={(1, "w-default")},
        session_ids=set(),
    )

    assert existing.is_dir()
    assert (existing / "file.txt").is_file()
    assert not orphan.exists()
    assert report["workspaces_removed"] == 1


def test_cleanup_removes_only_expired_orphan_session_dirs(tmp_path):
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=30)
    live = _make_old_dir(tmp_path / "2" / "live-session", cutoff)
    expired = _make_old_dir(tmp_path / "2" / "expired-session", cutoff)
    fresh = tmp_path / "2" / "fresh-session"
    fresh.mkdir(parents=True)

    report = cleanup_workspaces(
        tmp_path,
        cutoff,
        workspace_ids=set(),
        session_ids={"live-session"},
    )

    assert live.is_dir()
    assert not expired.exists()
    assert fresh.is_dir()  # 保留期内不删除
    assert report["sessions_removed"] == 1


def test_cleanup_dry_run_does_not_touch_filesystem(tmp_path):
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=30)
    orphan = _make_old_dir(tmp_path / "3" / "workspaces" / "w-orphan", cutoff)
    expired = _make_old_dir(tmp_path / "3" / "expired-session", cutoff)

    report = cleanup_workspaces(
        tmp_path,
        cutoff,
        workspace_ids=set(),
        session_ids=set(),
        dry_run=True,
    )

    assert orphan.is_dir() and expired.is_dir()
    assert report["workspaces_removed"] == 1
    assert report["sessions_removed"] == 1
    assert {Path(path) for path in report["removed"]} == {orphan, expired}
