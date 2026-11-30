"""过期数据清理：只删除保留期外的运行/事件/文件。"""

import datetime as dt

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


def _old() -> dt.datetime:
    return dt.datetime.now(dt.UTC) - dt.timedelta(days=60)


async def test_start_recovers_stale_running(agent_db):
    sid = await create_session(1, "chat", session=agent_db)
    old_run = await RunStore(agent_db).start(sid, "chat")
    await agent_db.execute(update(AgentRun).where(AgentRun.id == old_run).values(started_at=_old()))
    await agent_db.commit()

    new_run = await RunStore(agent_db).start(sid, "chat")
    assert new_run != old_run
    old = await agent_db.get(AgentRun, old_run)
    assert old.status == "error"
    assert old.finished_at is not None


async def test_purge_older_than_deletes_expired_only(agent_db):
    old_sid = await create_session(1, "chat", session=agent_db)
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

    fresh_sid = await create_session(1, "chat", session=agent_db)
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
