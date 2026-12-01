"""审批等待令牌加密与清理。"""

import datetime as dt

from agent_runtime.approvals import ApprovalStore
from agent_runtime.approvals.tokens import decrypt_token, encrypt_token
from agent_runtime.models import AgentApproval, ChatSession
from sqlalchemy import update


def test_token_roundtrip(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "unit-test-secret-0123456789abcdef")
    monkeypatch.delenv("AGENT_APPROVAL_TOKEN_KEY", raising=False)
    encrypted = encrypt_token("access-token-value")
    assert encrypted and encrypted != "access-token-value"
    assert decrypt_token(encrypted) == "access-token-value"


def test_token_wrong_key_is_rejected(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "key-one-0123456789abcdef")
    monkeypatch.delenv("AGENT_APPROVAL_TOKEN_KEY", raising=False)
    encrypted = encrypt_token("access-token-value")
    monkeypatch.setenv("JWT_SECRET", "key-two-fedcba9876543210")
    assert decrypt_token(encrypted) is None


async def test_approval_clears_token_on_decision(agent_db, monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "unit-test-secret-0123456789abcdef")
    from agent_runtime.workspaces.service import ensure_default_workspace

    workspace = await ensure_default_workspace(1, agent_db)
    agent_db.add(
        ChatSession(
            session_id="s-token",
            user_id=1,
            kind="chat",
            workspace_id=workspace.id,
        )
    )
    await agent_db.commit()
    store = ApprovalStore(agent_db)

    created = await store.create(
        session_id="s-token",
        run_id="run-token",
        agent="chat",
        tool="save_resume",
        arguments={"summary": {}},
        langgraph_thread_id="thread-token",
        encrypted_token=encrypt_token("secret"),
    )
    assert created["encrypted_token"]

    decided = await store.decide("s-token", created["id"], "approve", decided_by=1)
    assert decided is not None and decided["encrypted_token"] is None


async def test_claim_expired_keeps_token_for_sweeper(agent_db, monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "unit-test-secret-0123456789abcdef")
    from agent_runtime.workspaces.service import ensure_default_workspace

    workspace = await ensure_default_workspace(1, agent_db)
    agent_db.add(
        ChatSession(
            session_id="s-token-2",
            user_id=1,
            kind="chat",
            workspace_id=workspace.id,
        )
    )
    await agent_db.commit()
    store = ApprovalStore(agent_db)
    created = await store.create(
        session_id="s-token-2",
        run_id="run-token-2",
        agent="chat",
        tool="save_resume",
        arguments={"summary": {}},
        langgraph_thread_id="thread-token-2",
        encrypted_token=encrypt_token("secret"),
    )
    old = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=30)
    await agent_db.execute(
        update(AgentApproval).where(AgentApproval.id == created["id"]).values(requested_at=old)
    )
    await agent_db.commit()

    claimed = await store.claim_expired(dt.datetime.now(dt.UTC) - dt.timedelta(minutes=10))
    assert [row["id"] for row in claimed] == [created["id"]]
    assert decrypt_token(claimed[0]["encrypted_token"]) == "secret"

    await store.clear_token(created["id"])
    assert (await store.get("s-token-2", created["id"]))["encrypted_token"] is None
