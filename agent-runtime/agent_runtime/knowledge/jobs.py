"""异步入库任务的创建、查询、状态机与 worker 领取（全异步）。"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from ..framework.config import Settings
from .ingestion import build_document, validate_upload
from .models import KbChunk, KbDocument, KbJob, KnowledgeBase
from .service import KnowledgeError, can_read, can_write

JOB_STATUSES = ("queued", "running", "ready", "failed", "cancelled")
_TERMINAL = ("ready", "failed", "cancelled")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _access_filter(user: dict):
    if user.get("role") == "admin":
        return None
    return or_(
        KnowledgeBase.owner_user_id == user["id"],
        and_(
            KnowledgeBase.owner_user_id.is_(None),
            KnowledgeBase.visibility == "shared",
            KnowledgeBase.status == "active",
        ),
    )


def _filters(user, status=None, kb_id=None, q=None):
    conditions = []
    access = _access_filter(user)
    if access is not None:
        conditions.append(access)
    if status is not None:
        if status not in JOB_STATUSES:
            raise KnowledgeError("status 取值不合法")
        conditions.append(KbJob.status == status)
    if kb_id is not None:
        conditions.append(KbJob.kb_id == kb_id)
    if q:
        value = str(q).strip()[:100]
        if value:
            conditions.append(KbDocument.filename.ilike(f"%{value}%"))
    return conditions


def _select_rows(*columns):
    return (
        select(*columns)
        .join(KnowledgeBase, KnowledgeBase.id == KbJob.kb_id)
        .join(KbDocument, KbDocument.id == KbJob.document_id)
    )


def job_payload(job: KbJob, kb: KnowledgeBase, doc: KbDocument) -> dict:
    return {
        "id": job.id,
        "kb_id": job.kb_id,
        "kb_name": kb.name,
        "document_id": job.document_id,
        "filename": doc.filename,
        "size": doc.size,
        "status": job.status,
        "progress_current": job.progress_current,
        "progress_total": job.progress_total,
        "chunk_count": doc.chunk_count,
        "attempts": job.attempts,
        "error": job.error,
        "cancel_requested": job.cancel_requested,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


def _row_payload(row) -> dict:
    job, kb, doc = row
    return job_payload(job, kb, doc)


async def create_jobs(
    session: AsyncSession,
    kb: KnowledgeBase,
    user_id: int,
    files: list[tuple[str, bytes]],
    settings: Settings,
) -> dict:
    """all-or-nothing 校验后创建 queued 文档 + 任务；返回 jobs/skipped。"""
    if not files:
        raise KnowledgeError("请至少上传一个文件")
    if len(files) > settings.kb_batch_max_files:
        raise KnowledgeError(
            f"一次最多上传 {settings.kb_batch_max_files} 个文件",
            400,
            "batch_too_many",
        )
    total_bytes = sum(len(data) for _, data in files)
    if total_bytes > settings.kb_batch_max_bytes:
        raise KnowledgeError(
            f"批量文件总大小超过上限（{settings.kb_batch_max_bytes} 字节）",
            413,
            "payload_too_large",
        )

    validated: list[tuple[str, str, str, bytes]] = []
    for filename, data in files:
        name, checksum, content_type = await run_in_threadpool(
            validate_upload, filename, data, settings
        )
        validated.append((name, checksum, content_type, data))

    created: list[KbJob] = []
    created_docs: list[KbDocument] = []
    skipped: list[dict] = []
    seen: set[str] = set()
    try:
        for name, checksum, content_type, data in validated:
            if checksum in seen:
                skipped.append(
                    {
                        "filename": name,
                        "reason": "duplicate_in_batch",
                    }
                )
                continue
            seen.add(checksum)
            existing = (
                await session.scalars(
                    select(KbDocument).where(
                        KbDocument.kb_id == kb.id, KbDocument.checksum == checksum
                    )
                )
            ).first()
            if existing is not None:
                job = (
                    await session.scalars(select(KbJob).where(KbJob.document_id == existing.id))
                ).first()
                skipped.append(
                    {
                        "document_id": existing.id,
                        "job_id": job.id if job else None,
                        "filename": existing.filename,
                        "status": job.status if job else existing.status,
                        "reason": "exists",
                    }
                )
                continue

            doc = build_document(kb, name, checksum, content_type, data, status="queued")
            job = KbJob(
                id=str(uuid.uuid4()),
                kb_id=kb.id,
                document_id=doc.id,
                status="queued",
                attempts=0,
                progress_current=0,
                progress_total=0,
                error=None,
                cancel_requested=False,
                created_by=user_id,
                created_at=_now(),
            )
            session.add(doc)
            session.add(job)
            created_docs.append(doc)
            created.append(job)
        await session.commit()
    except Exception:
        await session.rollback()
        raise KnowledgeError("创建入库任务失败", 502, "job_create_failed") from None

    return {
        "jobs": [job_payload(job, kb, doc) for job, doc in zip(created, created_docs, strict=True)],
        "skipped": skipped,
    }


async def list_jobs(
    session: AsyncSession,
    user: dict,
    *,
    status: str | None = None,
    kb_id: str | None = None,
    q: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[dict], int]:
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    conditions = _filters(user, status, kb_id, q)

    count_stmt = (
        select(func.count(KbJob.id))
        .join(KnowledgeBase, KnowledgeBase.id == KbJob.kb_id)
        .join(KbDocument, KbDocument.id == KbJob.document_id)
    )
    if conditions:
        count_stmt = count_stmt.where(*conditions)
    total = int(await session.scalar(count_stmt) or 0)

    stmt = _select_rows(KbJob, KnowledgeBase, KbDocument)
    if conditions:
        stmt = stmt.where(*conditions)
    stmt = stmt.order_by(KbJob.created_at.desc()).limit(limit).offset(offset)
    rows = (await session.execute(stmt)).all()
    return [_row_payload(row) for row in rows], total


async def get_job(session: AsyncSession, job_id: str, user: dict) -> dict:
    row = (
        await session.execute(
            _select_rows(KbJob, KnowledgeBase, KbDocument).where(KbJob.id == job_id)
        )
    ).first()
    if row is None or not can_read(row[1], user):
        raise KnowledgeError("任务不存在", 404, "not_found")
    return job_payload(row[0], row[1], row[2])


async def _require_write(
    session: AsyncSession, job_id: str, user: dict
) -> tuple[KbJob, KnowledgeBase, KbDocument]:
    row = (
        await session.execute(
            _select_rows(KbJob, KnowledgeBase, KbDocument).where(KbJob.id == job_id)
        )
    ).first()
    if row is None or not can_read(row[1], user):
        raise KnowledgeError("任务不存在", 404, "not_found")
    if not can_write(row[1], user):
        raise KnowledgeError("无权操作该任务", 403, "forbidden")
    return row[0], row[1], row[2]


async def retry_job(session: AsyncSession, job_id: str, user: dict) -> dict:
    job, kb, doc = await _require_write(session, job_id, user)
    if job.status not in ("failed", "cancelled"):
        raise KnowledgeError("只有失败或已取消的任务可以重试", 409, "invalid_job_state")
    now = _now()
    job.status = "queued"
    job.cancel_requested = False
    job.error = None
    job.progress_current = 0
    job.progress_total = 0
    job.started_at = None
    job.finished_at = None
    doc.status = "queued"
    doc.error = None
    doc.chunk_count = 0
    doc.updated_at = now
    await session.commit()
    return job_payload(job, kb, doc)


async def cancel_job(session: AsyncSession, job_id: str, user: dict) -> dict:
    job, kb, doc = await _require_write(session, job_id, user)
    if job.status == "queued":
        now = _now()
        job.status = "cancelled"
        job.finished_at = now
        doc.status = "cancelled"
        doc.chunk_count = 0
        doc.error = None
        doc.updated_at = now
        await session.commit()
        return job_payload(job, kb, doc)
    if job.status == "running":
        job.cancel_requested = True
        await session.commit()
        return job_payload(job, kb, doc)
    raise KnowledgeError("该任务已结束，无法取消", 409, "invalid_job_state")


async def claim_job(session: AsyncSession) -> KbJob | None:
    stmt = (
        select(KbJob)
        .where(KbJob.status == "queued")
        .order_by(KbJob.created_at)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    job = (await session.scalars(stmt)).first()
    if job is None:
        return None
    job.status = "running"
    job.attempts += 1
    job.started_at = _now()
    job.finished_at = None
    await session.commit()
    return job


async def recover_stale_jobs(session: AsyncSession, settings: Settings) -> int:
    cutoff = _now() - dt.timedelta(seconds=settings.kb_job_stale_seconds)
    jobs = list(
        (
            await session.scalars(
                select(KbJob).where(KbJob.status == "running", KbJob.started_at < cutoff)
            )
        ).all()
    )
    if not jobs:
        return 0
    now = _now()
    for job in jobs:
        job.status = "failed"
        job.error = "worker 处理超时"
        job.finished_at = now
        doc = await session.get(KbDocument, job.document_id)
        if doc is not None:
            await session.execute(delete(KbChunk).where(KbChunk.document_id == doc.id))
            doc.status = "failed"
            doc.chunk_count = 0
            doc.error = "worker 处理超时"
            doc.updated_at = now
    await session.commit()
    return len(jobs)
