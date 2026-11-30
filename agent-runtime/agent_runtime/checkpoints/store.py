"""Agent Runtime 的产品级 checkpoint 存储。

checkpoint 本身映射 LangGraph thread/checkpoint；回退时按消息/事件游标截断业务表，
并删除 checkpoint 之后的审批、运行与摘要版本。简历等外部副作用由应用层恢复。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import (
    AgentApproval,
    AgentCheckpoint,
    AgentEvent,
    AgentRun,
    Message,
    SessionSummary,
)


def _checkpoint_dict(row: AgentCheckpoint) -> dict[str, Any]:
    return {
        "id": row.id,
        "session_id": row.session_id,
        "run_id": row.run_id,
        "kind": row.kind,
        "label": row.label,
        "message_id": row.message_id,
        "event_id": row.event_id,
        "langgraph_thread_id": row.langgraph_thread_id,
        "langgraph_checkpoint_id": row.langgraph_checkpoint_id,
        "state": row.state,
        "created_at": row.created_at,
    }


class CheckpointStore:
    """基于 AsyncSession 的 checkpoint 读写；方法自行 commit。"""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def create(
        self,
        *,
        session_id: str,
        kind: str,
        label: str | None = None,
        run_id: str | None = None,
        message_id: int | None = None,
        event_id: int | None = None,
        langgraph_thread_id: str | None = None,
        langgraph_checkpoint_id: str | None = None,
        state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        row = AgentCheckpoint(
            id=str(uuid.uuid4()),
            session_id=session_id,
            run_id=run_id,
            kind=kind,
            label=label,
            message_id=message_id,
            event_id=event_id,
            langgraph_thread_id=langgraph_thread_id,
            langgraph_checkpoint_id=langgraph_checkpoint_id,
            state=state or {},
        )
        self._session.add(row)
        await self._session.commit()
        await self._session.refresh(row)
        return _checkpoint_dict(row)

    async def list(self, session_id: str) -> list[dict[str, Any]]:
        rows = (
            await self._session.scalars(
                select(AgentCheckpoint)
                .where(AgentCheckpoint.session_id == session_id)
                .order_by(AgentCheckpoint.created_at.desc(), AgentCheckpoint.id.desc())
            )
        ).all()
        return [_checkpoint_dict(row) for row in rows]

    async def get(self, session_id: str, checkpoint_id: str) -> dict[str, Any] | None:
        row = await self._session.get(AgentCheckpoint, checkpoint_id)
        if row is None or row.session_id != session_id:
            return None
        return _checkpoint_dict(row)

    async def delete_after(
        self,
        target: dict[str, Any],
        *,
        summary_version: int | None = None,
    ) -> dict[str, int]:
        """删除目标 checkpoint 之后的业务数据；target 由 :meth:`get` 返回。"""
        session_id = target["session_id"]
        message_id = target.get("message_id")
        event_id = target.get("event_id")
        created_at = target["created_at"]

        message_stmt = delete(Message).where(Message.session_id == session_id)
        if message_id is not None:
            message_stmt = message_stmt.where(Message.id > message_id)

        event_stmt = delete(AgentEvent).where(AgentEvent.session_id == session_id)
        if event_id is not None:
            event_stmt = event_stmt.where(AgentEvent.id > event_id)

        run_stmt = delete(AgentRun).where(
            AgentRun.session_id == session_id,
            AgentRun.started_at > created_at,
        )
        approval_stmt = delete(AgentApproval).where(
            AgentApproval.session_id == session_id,
            AgentApproval.requested_at > created_at,
        )
        checkpoint_stmt = delete(AgentCheckpoint).where(
            AgentCheckpoint.session_id == session_id,
            AgentCheckpoint.created_at > created_at,
            AgentCheckpoint.id != target["id"],
        )
        summary_stmt = delete(SessionSummary).where(SessionSummary.session_id == session_id)
        if summary_version is not None:
            summary_stmt = summary_stmt.where(SessionSummary.version > summary_version)

        counts: dict[str, int] = {}
        for name, stmt in (
            ("messages", message_stmt),
            ("events", event_stmt),
            ("runs", run_stmt),
            ("approvals", approval_stmt),
            ("checkpoints", checkpoint_stmt),
            ("summaries", summary_stmt),
        ):
            result = await self._session.execute(stmt)
            counts[name] = getattr(result, "rowcount", 0) or 0
        await self._session.commit()
        return counts
