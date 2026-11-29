"""过期数据清理：只删除保留期外的运行/事件/文件。"""

import datetime as dt

from sqlalchemy import select, update

from agent_runtime.framework.models import UserMessageEvent
from agent_runtime.framework.persistence import (
    DbFileStore,
    EventStore,
    RunStore,
    purge_older_than,
)
from agent_runtime.history import create_session
from agent_runtime.models import AgentEvent, AgentFile, AgentRun


def _old() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=60)


def test_start_recovers_stale_running(agent_db):
    """进程崩溃遗留的 running 在下次 start 时被置为 error，不再永久 409。"""
    sid = create_session(1, "chat", session=agent_db)
    old_run = RunStore(agent_db).start(sid, "chat")
    agent_db.execute(
        update(AgentRun)
        .where(AgentRun.id == old_run)
        .values(started_at=_old())
    )
    agent_db.commit()

    new_run = RunStore(agent_db).start(sid, "chat")
    assert new_run != old_run
    old = agent_db.get(AgentRun, old_run)
    assert old.status == "error"
    assert old.finished_at is not None


def test_purge_older_than_deletes_expired_only(agent_db):
    old_sid = create_session(1, "chat", session=agent_db)
    old_run = RunStore(agent_db).start(old_sid, "chat")
    EventStore(agent_db).append(
        UserMessageEvent(
            session_id=old_sid, run_id=old_run, agent="chat", content="旧消息"
        )
    )
    DbFileStore(agent_db).write(old_sid, "old.txt", b"old", "text/plain")
    agent_db.execute(
        update(AgentRun)
        .where(AgentRun.id == old_run)
        .values(started_at=_old(), finished_at=_old())
    )
    agent_db.execute(
        update(AgentFile)
        .where(AgentFile.session_id == old_sid)
        .values(updated_at=_old())
    )
    agent_db.commit()

    fresh_sid = create_session(1, "chat", session=agent_db)
    fresh_run = RunStore(agent_db).start(fresh_sid, "chat")
    EventStore(agent_db).append(
        UserMessageEvent(
            session_id=fresh_sid, run_id=fresh_run, agent="chat", content="新消息"
        )
    )
    DbFileStore(agent_db).write(fresh_sid, "fresh.txt", b"fresh")

    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)
    result = purge_older_than(agent_db, cutoff)

    assert result == {"runs": 1, "events": 1, "files": 1}
    assert agent_db.scalar(
        select(AgentRun).where(AgentRun.id == old_run)
    ) is None
    assert agent_db.scalar(
        select(AgentEvent).where(AgentEvent.run_id == old_run)
    ) is None
    assert agent_db.scalar(
        select(AgentFile).where(AgentFile.session_id == old_sid)
    ) is None

    assert agent_db.scalar(
        select(AgentRun).where(AgentRun.id == fresh_run)
    ) is not None
    assert agent_db.scalar(
        select(AgentEvent).where(AgentEvent.run_id == fresh_run)
    ) is not None
    assert DbFileStore(agent_db).read(fresh_sid, "fresh.txt") == b"fresh"
