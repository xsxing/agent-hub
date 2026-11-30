"""工具审批的持久化状态机。

LangGraph 图通过 ``interrupt()`` 暂停；这里保存待审批项供 API 查询与决策。
状态只允许从 ``pending`` 前进一步，重复/并发决策不会重复执行工具。
"""

from __future__ import annotations

import builtins
import datetime as dt
import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AgentApproval

PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
EXPIRED = "expired"
CANCELLED = "cancelled"

DECISIONS = {
    "approve": APPROVED,
    "reject": REJECTED,
}


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def approval_dict(row: AgentApproval) -> dict[str, Any]:
    return {
        "id": row.id,
        "session_id": row.session_id,
        "run_id": row.run_id,
        "agent": row.agent,
        "langgraph_thread_id": row.langgraph_thread_id,
        "encrypted_token": row.encrypted_token,
        "tool": row.tool,
        "arguments": row.arguments,
        "status": row.status,
        "reason": row.reason,
        "requested_at": row.requested_at,
        "decided_at": row.decided_at,
        "decided_by": row.decided_by,
    }


class ApprovalStore:
    """审批记录的读写；方法自行 commit。"""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def create(
        self,
        *,
        session_id: str,
        run_id: str,
        agent: str,
        tool: str,
        arguments: dict[str, Any],
        langgraph_thread_id: str | None = None,
        encrypted_token: str | None = None,
    ) -> dict[str, Any]:
        row = AgentApproval(
            id=str(uuid.uuid4()),
            session_id=session_id,
            run_id=run_id,
            agent=agent,
            langgraph_thread_id=langgraph_thread_id,
            encrypted_token=encrypted_token,
            tool=tool,
            arguments=arguments,
            status=PENDING,
        )
        self._session.add(row)
        await self._session.commit()
        await self._session.refresh(row)
        return approval_dict(row)

    async def get(self, session_id: str, approval_id: str) -> dict[str, Any] | None:
        row = await self._session.get(AgentApproval, approval_id)
        if row is None or row.session_id != session_id:
            return None
        return approval_dict(row)

    async def list(
        self,
        session_id: str,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        stmt = select(AgentApproval).where(AgentApproval.session_id == session_id)
        if status:
            stmt = stmt.where(AgentApproval.status == status)
        stmt = stmt.order_by(AgentApproval.requested_at.desc()).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [approval_dict(row) for row in rows]

    async def decide(
        self,
        session_id: str,
        approval_id: str,
        decision: str,
        *,
        decided_by: int | None = None,
        reason: str | None = None,
    ) -> dict[str, Any] | None:
        """原子地把 pending 转为 approved/rejected；已决策返回当前状态。"""
        status = DECISIONS.get(decision)
        if status is None:
            raise ValueError(f"未知审批决定: {decision!r}")

        await self._session.execute(
            update(AgentApproval)
            .where(
                AgentApproval.id == approval_id,
                AgentApproval.session_id == session_id,
                AgentApproval.status == PENDING,
            )
            .values(
                status=status,
                reason=reason,
                decided_at=_now(),
                decided_by=decided_by,
                encrypted_token=None,
            )
        )
        await self._session.commit()
        return await self.get(session_id, approval_id)

    async def cancel_for_run(self, run_id: str) -> int:
        result = await self._session.execute(
            update(AgentApproval)
            .where(
                AgentApproval.run_id == run_id,
                AgentApproval.status == PENDING,
            )
            .values(status=CANCELLED, decided_at=_now(), encrypted_token=None)
        )
        await self._session.commit()
        return getattr(result, "rowcount", 0) or 0

    async def clear_token(self, approval_id: str) -> None:
        await self._session.execute(
            update(AgentApproval)
            .where(AgentApproval.id == approval_id)
            .values(encrypted_token=None)
        )
        await self._session.commit()

    async def claim_expired(self, cutoff: dt.datetime) -> builtins.list[dict[str, Any]]:
        """把超时 pending 置为 expired 并返回；多 worker 只有一个能 claim。"""
        rows = (
            await self._session.scalars(
                update(AgentApproval)
                .where(
                    AgentApproval.status == PENDING,
                    AgentApproval.requested_at < cutoff,
                )
                .values(status=EXPIRED, decided_at=_now())
                .returning(AgentApproval)
            )
        ).all()
        await self._session.commit()
        return [approval_dict(row) for row in rows]
