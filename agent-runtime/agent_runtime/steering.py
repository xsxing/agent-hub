"""运行中补充要求（mid-run steering）存储。

状态机：pending -> applied（在下一个模型步骤前生效）
        或 pending -> withdrawn（生效前用户撤回）
        或 pending -> unapplied（运行在生效前结束）
状态变更全部用条件 UPDATE，保证撤回与生效竞态下只有一个成功。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .models import AgentRun, AgentSteering


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class SteeringStateError(Exception):
    """补充要求状态不允许当前操作（如已生效后撤回）。"""


def steering_payload(row: AgentSteering) -> dict[str, Any]:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "session_id": row.session_id,
        "content": row.content,
        "status": row.status,
        "applied_step": row.applied_step,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "applied_at": row.applied_at.isoformat() if row.applied_at else None,
        "withdrawn_at": row.withdrawn_at.isoformat() if row.withdrawn_at else None,
    }


class SteeringStore:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def submit(
        self,
        *,
        run_id: str,
        session_id: str,
        agent: str,
        content: str,
    ) -> AgentSteering:
        run = await self._session.get(AgentRun, run_id)
        if run is None or run.session_id != session_id:
            raise LookupError("运行不存在")
        if run.status != "running":
            raise SteeringStateError("运行已结束，不能提交补充要求")
        now = _now()
        row = AgentSteering(
            run_id=run_id,
            session_id=session_id,
            agent=agent,
            content=content,
            status="pending",
            created_at=now,
            updated_at=now,
        )
        self._session.add(row)
        await self._session.commit()
        await self._session.refresh(row)
        return row

    async def withdraw(self, *, session_id: str, run_id: str, steering_id: int) -> AgentSteering:
        row = await self._session.get(AgentSteering, steering_id)
        if row is None or row.session_id != session_id or row.run_id != run_id:
            raise LookupError("补充要求不存在")
        now = _now()
        result = await self._session.execute(
            update(AgentSteering)
            .where(AgentSteering.id == steering_id, AgentSteering.status == "pending")
            .values(status="withdrawn", withdrawn_at=now, updated_at=now)
        )
        await self._session.commit()
        if result.rowcount == 0:  # type: ignore[attr-defined]
            await self._session.refresh(row)
            raise SteeringStateError(f"补充要求当前状态为 {row.status}，不能撤回")
        await self._session.refresh(row)
        return row

    async def consume_pending(self, *, run_id: str, step: int) -> list[AgentSteering]:
        """原子消费该 run 所有 pending 补充要求，返回生效列表。"""
        rows = list(
            (
                await self._session.scalars(
                    select(AgentSteering)
                    .where(
                        AgentSteering.run_id == run_id,
                        AgentSteering.status == "pending",
                    )
                    .order_by(AgentSteering.id.asc())
                )
            ).all()
        )
        applied: list[AgentSteering] = []
        now = _now()
        for row in rows:
            result = await self._session.execute(
                update(AgentSteering)
                .where(AgentSteering.id == row.id, AgentSteering.status == "pending")
                .values(
                    status="applied",
                    applied_step=step,
                    applied_at=now,
                    updated_at=now,
                )
            )
            if result.rowcount:  # type: ignore[attr-defined]
                applied.append(row)
        await self._session.commit()
        for row in applied:
            await self._session.refresh(row)
        return applied

    async def mark_unapplied(self, *, run_id: str) -> list[AgentSteering]:
        """运行结束时把仍 pending 的补充要求标记为未应用。"""
        rows = list(
            (
                await self._session.scalars(
                    select(AgentSteering).where(
                        AgentSteering.run_id == run_id,
                        AgentSteering.status == "pending",
                    )
                )
            ).all()
        )
        unapplied: list[AgentSteering] = []
        now = _now()
        for row in rows:
            result = await self._session.execute(
                update(AgentSteering)
                .where(AgentSteering.id == row.id, AgentSteering.status == "pending")
                .values(status="unapplied", updated_at=now)
            )
            if result.rowcount:  # type: ignore[attr-defined]
                unapplied.append(row)
        await self._session.commit()
        for row in unapplied:
            await self._session.refresh(row)
        return unapplied

    async def list_for_session(self, session_id: str) -> list[AgentSteering]:
        return list(
            (
                await self._session.scalars(
                    select(AgentSteering)
                    .where(AgentSteering.session_id == session_id)
                    .order_by(AgentSteering.id.asc())
                )
            ).all()
        )
