"""产品级 checkpoint 存储：创建、列表、归属与回退截断。"""

import asyncio

from agent_runtime.checkpoints import CheckpointStore
from agent_runtime.checkpoints.api import _public
from agent_runtime.models import (
    AgentApproval,
    AgentCheckpoint,
    AgentRun,
    ChatSession,
    Message,
    SessionSummary,
)
from sqlalchemy import select


def test_public_checkpoint_exposes_stage():
    row = {
        "id": "cp-1",
        "kind": "auto",
        "label": "工具 list_resumes 后",
        "created_at": None,
        "message_id": 3,
        "event_id": 8,
        "state": {"stage": "tool_result"},
    }

    assert _public(row)["stage"] == "tool_result"


def test_public_checkpoint_stage_is_empty_for_legacy_rows():
    row = {
        "id": "cp-old",
        "kind": "auto",
        "label": None,
        "created_at": None,
        "message_id": 1,
        "event_id": 2,
        "state": {},
    }

    assert _public(row)["stage"] is None


async def _make_session(db, session_id: str = "s-cp") -> None:
    from agent_runtime.workspaces.service import ensure_default_workspace

    workspace = await ensure_default_workspace(1, db)
    db.add(
        ChatSession(
            session_id=session_id,
            user_id=1,
            kind="chat",
            workspace_id=workspace.id,
        )
    )
    await db.commit()


async def test_create_list_and_get(agent_db):
    await _make_session(agent_db)
    store = CheckpointStore(agent_db)

    created = await store.create(
        session_id="s-cp",
        kind="manual",
        label="before edit",
        message_id=3,
        event_id=9,
        langgraph_thread_id="thread-1",
        langgraph_checkpoint_id="cp-1",
        state={"resume_snapshots": []},
    )

    assert created["label"] == "before edit"
    assert created["langgraph_thread_id"] == "thread-1"
    listed = await store.list("s-cp")
    assert [item["id"] for item in listed] == [created["id"]]
    assert await store.get("s-cp", created["id"]) == created
    assert await store.get("other-session", created["id"]) is None


async def test_delete_after_truncates_business_rows(agent_db):
    await _make_session(agent_db)
    store = CheckpointStore(agent_db)

    first = Message(session_id="s-cp", role="user", content="one")
    second = Message(session_id="s-cp", role="assistant", content="two")
    agent_db.add_all([first, second])
    await agent_db.commit()
    await agent_db.refresh(first)
    await agent_db.refresh(second)

    target = await store.create(session_id="s-cp", kind="auto", message_id=first.id, event_id=0)
    await asyncio.sleep(0.01)

    run = AgentRun(id="run-2", session_id="s-cp", agent="chat", status="completed")
    approval = AgentApproval(
        id="appr-2",
        session_id="s-cp",
        run_id="run-2",
        agent="chat",
        tool="save_resume",
        arguments={},
        status="rejected",
    )
    later = AgentCheckpoint(
        id="later",
        session_id="s-cp",
        kind="auto",
        state={},
    )
    summary_v1 = SessionSummary(
        id="sum-1", session_id="s-cp", summary="v1", version=1, active=False
    )
    summary_v2 = SessionSummary(id="sum-2", session_id="s-cp", summary="v2", version=2, active=True)
    agent_db.add_all([run, approval, later, summary_v1, summary_v2])
    await agent_db.commit()

    counts = await store.delete_after(target, summary_version=1)

    assert counts["messages"] == 1
    assert counts["runs"] >= 1
    assert counts["approvals"] >= 1
    assert counts["checkpoints"] >= 1
    assert counts["summaries"] >= 1

    remaining_messages = (await agent_db.scalars(select(Message))).all()
    assert [row.id for row in remaining_messages] == [first.id]
    assert (await agent_db.scalars(select(AgentRun))).all() == []
    assert (await agent_db.scalars(select(SessionSummary))).all()
    assert [row.version for row in (await agent_db.scalars(select(SessionSummary))).all()] == [1]
