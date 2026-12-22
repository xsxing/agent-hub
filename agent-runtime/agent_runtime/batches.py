"""批量运行：批次/条目落库、后台顺序领取与状态汇总。"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .models import BatchItem, BatchJob

TERMINAL_ITEM_STATUSES = ("completed", "error", "cancelled")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def item_payload(item: BatchItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "batch_id": item.batch_id,
        "position": item.position,
        "agent": item.agent,
        "message": item.message,
        "session_id": item.session_id,
        "workspace_id": item.workspace_id,
        "options": item.options,
        "status": item.status,
        "run_id": item.run_id,
        "result": item.result,
        "error": item.error,
        "created_at": _iso(item.created_at),
        "started_at": _iso(item.started_at),
        "finished_at": _iso(item.finished_at),
    }


def batch_payload(batch: BatchJob, items: list[BatchItem]) -> dict[str, Any]:
    counts = {
        "total": len(items),
        "queued": sum(1 for item in items if item.status == "queued"),
        "running": sum(1 for item in items if item.status == "running"),
        "completed": sum(1 for item in items if item.status == "completed"),
        "error": sum(1 for item in items if item.status == "error"),
        "cancelled": sum(1 for item in items if item.status == "cancelled"),
    }
    ordered = sorted(items, key=lambda item: item.position)
    return {
        "id": batch.id,
        "user_id": batch.user_id,
        "name": batch.name,
        "status": batch.status,
        "counts": counts,
        "created_at": _iso(batch.created_at),
        "updated_at": _iso(batch.updated_at),
        "finished_at": _iso(batch.finished_at),
        "items": [item_payload(item) for item in ordered],
    }


async def create_batch(
    session: AsyncSession,
    *,
    user_id: int,
    name: str | None,
    items: list[dict[str, Any]],
    encrypted_token: str | None,
    encrypted_refresh_token: str | None = None,
    now: dt.datetime | None = None,
) -> BatchJob:
    now = now or _now()
    batch = BatchJob(
        id=str(uuid.uuid4()),
        user_id=user_id,
        name=name,
        status="queued",
        encrypted_token=encrypted_token,
        encrypted_refresh_token=encrypted_refresh_token,
        created_at=now,
        updated_at=now,
    )
    session.add(batch)
    await session.flush()
    for position, item in enumerate(items):
        session.add(
            BatchItem(
                id=str(uuid.uuid4()),
                batch_id=batch.id,
                position=position,
                agent=item["agent"],
                message=item["message"],
                session_id=item.get("session_id"),
                workspace_id=item.get("workspace_id"),
                options=item.get("options") or None,
                status="queued",
                created_at=now,
            )
        )
    await session.commit()
    return batch


async def load_items(session: AsyncSession, batch_id: str) -> list[BatchItem]:
    return list(
        (
            await session.scalars(
                select(BatchItem)
                .where(BatchItem.batch_id == batch_id)
                .order_by(BatchItem.position, BatchItem.id)
            )
        ).all()
    )


async def list_batches(session: AsyncSession, user_id: int) -> list[BatchJob]:
    return list(
        (
            await session.scalars(
                select(BatchJob)
                .where(BatchJob.user_id == user_id)
                .order_by(BatchJob.created_at.desc(), BatchJob.id.desc())
            )
        ).all()
    )


async def get_owned_batch(session: AsyncSession, batch_id: str, user_id: int) -> BatchJob | None:
    return await session.scalar(
        select(BatchJob).where(BatchJob.id == batch_id, BatchJob.user_id == user_id)
    )


async def claim_queued_items(
    session: AsyncSession,
    now: dt.datetime,
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """原子领取 queued 条目并置为 running（按创建时间与位置顺序）。"""
    rows = list(
        (
            await session.scalars(
                select(BatchItem)
                .where(BatchItem.status == "queued")
                .order_by(BatchItem.created_at, BatchItem.position, BatchItem.id)
                .with_for_update(skip_locked=True)
                .limit(limit)
            )
        ).all()
    )
    claimed: list[dict[str, Any]] = []
    batch_ids: set[str] = set()
    for item in rows:
        item.status = "running"
        item.started_at = now
        batch_ids.add(item.batch_id)
        options = item.options if isinstance(item.options, dict) else {}
        claimed.append(
            {
                "item_id": item.id,
                "batch_id": item.batch_id,
                "agent": item.agent,
                "message": item.message,
                "session_id": item.session_id,
                "workspace_id": item.workspace_id,
                "options": dict(options),
            }
        )
    if batch_ids:
        await session.execute(
            update(BatchJob)
            .where(BatchJob.id.in_(batch_ids), BatchJob.status == "queued")
            .values(status="running", updated_at=now)
        )
    await session.commit()
    return claimed


async def _recompute_batch_status(session: AsyncSession, batch: BatchJob, now: dt.datetime) -> None:
    items = await load_items(session, batch.id)
    statuses = [item.status for item in items]
    if any(status in ("queued", "running") for status in statuses):
        if any(status != "queued" for status in statuses):
            batch.status = "running"
            batch.finished_at = None
        else:
            batch.status = "queued"
            batch.finished_at = None
    elif not statuses or all(status == "completed" for status in statuses):
        batch.status = "completed"
        batch.finished_at = now
    elif all(status in ("error", "cancelled") for status in statuses):
        batch.status = "error"
        batch.finished_at = now
    else:
        batch.status = "partial"
        batch.finished_at = now
    batch.updated_at = now


async def finish_batch_item(
    session: AsyncSession,
    *,
    item_id: str,
    status: str,
    run_id: str | None = None,
    result: str | None = None,
    error: str | None = None,
    session_id: str | None = None,
    finished_at: dt.datetime | None = None,
) -> BatchItem | None:
    """写入条目终态并重算所属批次状态；条目已删除时返回 None。"""
    now = finished_at or _now()
    item = await session.get(BatchItem, item_id)
    if item is None:
        return None
    item.status = status
    if run_id is not None:
        item.run_id = run_id
    item.result = result
    item.error = error
    if session_id is not None:
        item.session_id = session_id
    item.finished_at = now
    await session.flush()
    batch = await session.get(BatchJob, item.batch_id)
    if batch is not None:
        await _recompute_batch_status(session, batch, now)
    await session.commit()
    return item


__all__ = [
    "TERMINAL_ITEM_STATUSES",
    "batch_payload",
    "claim_queued_items",
    "create_batch",
    "finish_batch_item",
    "get_owned_batch",
    "item_payload",
    "list_batches",
    "load_items",
]
