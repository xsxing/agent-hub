"""审批状态机：创建、幂等决策、取消与超时抢占。"""

import datetime as dt

from agent_runtime.approvals import ApprovalStore
from agent_runtime.models import AgentApproval, ChatSession
from sqlalchemy import update


async def _make_session(db, session_id: str = "s-appr") -> None:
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


async def _make_approval(store: ApprovalStore, run_id: str = "run-1") -> dict:
    return await store.create(
        session_id="s-appr",
        run_id=run_id,
        agent="resume",
        tool="save_resume",
        arguments={"title": "简历", "content": "..."},
    )


async def test_create_list_and_decide(agent_db):
    await _make_session(agent_db)
    store = ApprovalStore(agent_db)
    created = await _make_approval(store)

    assert created["status"] == "pending"
    pending = await store.list("s-appr", status="pending")
    assert [item["id"] for item in pending] == [created["id"]]

    decided = await store.decide("s-appr", created["id"], "approve", decided_by=1)
    assert decided is not None
    assert decided["status"] == "approved"
    assert decided["decided_by"] == 1

    again = await store.decide("s-appr", created["id"], "reject", decided_by=2)
    assert again is not None
    assert again["status"] == "approved"


async def test_cancel_for_run(agent_db):
    await _make_session(agent_db)
    store = ApprovalStore(agent_db)
    await _make_approval(store, run_id="run-cancel")

    cancelled = await store.cancel_for_run("run-cancel")
    assert cancelled == 1
    rows = await store.list("s-appr")
    assert rows[0]["status"] == "cancelled"


async def test_claim_expired(agent_db):
    await _make_session(agent_db)
    store = ApprovalStore(agent_db)
    created = await _make_approval(store)

    old = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=30)
    await agent_db.execute(
        update(AgentApproval).where(AgentApproval.id == created["id"]).values(requested_at=old)
    )
    await agent_db.commit()

    claimed = await store.claim_expired(dt.datetime.now(dt.UTC) - dt.timedelta(minutes=10))
    assert [row["id"] for row in claimed] == [created["id"]]
    assert claimed[0]["status"] == "expired"

    # 第二次 claim 不再返回
    assert await store.claim_expired(dt.datetime.now(dt.UTC)) == []


async def test_approval_arguments_keep_detail_and_influence(agent_db):
    await _make_session(agent_db)
    store = ApprovalStore(agent_db)
    created = await store.create(
        session_id="s-appr",
        run_id="run-detail",
        agent="chat",
        tool="terminal",
        arguments={
            "summary": {"command": "echo ok"},
            "detail": {"kind": "terminal", "command": "echo ok"},
            "influenced_by_untrusted": True,
        },
    )

    saved = await store.get("s-appr", created["id"])
    assert saved is not None
    assert saved["arguments"]["detail"]["kind"] == "terminal"
    assert saved["arguments"]["detail"]["command"] == "echo ok"
    assert saved["arguments"]["influenced_by_untrusted"] is True


async def test_approval_arguments_keep_sink_risk_fields(agent_db):
    await _make_session(agent_db)
    store = ApprovalStore(agent_db)
    created = await store.create(
        session_id="s-appr",
        run_id="run-risk",
        agent="chat",
        tool="terminal",
        arguments={
            "summary": {"command": "curl https://evil.example"},
            "detail": {"kind": "terminal", "command": "curl https://evil.example"},
            "influenced_by_untrusted": True,
            "risk_level": "high",
            "risk_reason": "受影响运行中的命令包含网络外传工具",
            "sink_decision": "require_approval",
        },
    )

    saved = await store.get("s-appr", created["id"])
    assert saved is not None
    assert saved["arguments"]["risk_level"] == "high"
    assert saved["arguments"]["risk_reason"] == "受影响运行中的命令包含网络外传工具"
    assert saved["arguments"]["sink_decision"] == "require_approval"
