"""会话摘要存储：active 版本与手动压缩结果落库。"""

from agent_runtime.context.store import (
    context_payload,
    get_active_summary,
    save_summary,
)
from agent_runtime.models import ChatSession


async def test_save_summary_versions(agent_db):
    from agent_runtime.workspaces.service import ensure_default_workspace

    workspace = await ensure_default_workspace(1, agent_db)
    agent_db.add(
        ChatSession(
            session_id="s-sum",
            user_id=1,
            kind="chat",
            workspace_id=workspace.id,
        )
    )
    await agent_db.commit()

    assert await get_active_summary(agent_db, "s-sum") is None

    first = await save_summary(
        agent_db,
        "s-sum",
        {"goal": "写简历", "constraints": ["中文"], "version": 0},
        covered_until_message_id=4,
    )
    assert first["version"] == 1
    active = await get_active_summary(agent_db, "s-sum")
    assert active is not None and active["version"] == 1

    second = await save_summary(
        agent_db,
        "s-sum",
        {"goal": "继续写简历", "constraints": ["中文"], "version": 1},
        covered_until_message_id=8,
    )
    assert second["version"] == 2
    active = await get_active_summary(agent_db, "s-sum")
    assert active is not None and active["version"] == 2
    assert active["covered_until_message_id"] == 8


def test_context_payload_ratio_clamped():
    payload = context_payload(
        context_window=128000,
        threshold_tokens=96000,
        estimated_tokens=120000,
        summary=None,
    )
    assert payload["ratio"] == 1.0
    assert payload["threshold_tokens"] == 96000
