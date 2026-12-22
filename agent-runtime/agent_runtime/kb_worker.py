"""知识库异步入库 worker。

独立进程（``python -m agent_runtime.kb_worker``），不暴露端口，不阻塞
agent-runtime/gateway 启动。循环领取 queued 任务，调用共享的
``process_document``；embedding 不可用时任务失败并记录原因，worker 继续运行。
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from .app import create_app
from .extensions import ensure_database_ready
from .framework.config import Settings
from .knowledge.embeddings import get_provider
from .knowledge.followups import check_watches_for_document
from .knowledge.ingestion import process_document
from .knowledge.jobs import claim_job, recover_stale_jobs
from .knowledge.models import KbChunk, KbDocument, KbJob
from .knowledge.service import KnowledgeError

logger = logging.getLogger(__name__)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def _fail(session: AsyncSession, job: KbJob, doc: KbDocument | None, message: str) -> None:
    job.status = "failed"
    job.error = message[:500]
    job.finished_at = _now()
    if doc is not None:
        await session.execute(delete(KbChunk).where(KbChunk.document_id == doc.id))
        doc.status = "failed"
        doc.error = message[:500]
        doc.chunk_count = 0
        doc.updated_at = _now()
    await session.commit()


async def process_claimed_job(app, session: AsyncSession, job: KbJob, settings: Settings) -> None:
    """处理一个已领取（running）的任务；所有结果落库，不向调用方抛业务错误。"""
    job_id = job.id
    doc = await session.get(KbDocument, job.document_id)
    if doc is None:
        await _fail(session, job, None, "文档不存在")
        return

    provider = get_provider(app.config, settings)
    if provider is None:
        await _fail(session, job, doc, "知识库未配置 embedding 服务")
        return

    async def on_progress(done: int, total: int) -> None:
        job.progress_current = done
        job.progress_total = total
        await session.commit()

    async def cancel_check() -> bool:
        await session.refresh(job)
        return bool(job.cancel_requested)

    async def on_ready(ready_doc) -> None:
        await check_watches_for_document(
            session,
            ready_doc,
            settings,
            provider=provider,
            app_config=app.config,
        )

    try:
        result = await process_document(
            session,
            doc,
            settings,
            provider,
            on_progress=on_progress,
            cancel_check=cancel_check,
            on_ready=on_ready,
        )
        job = await session.get(KbJob, job_id) or job
        job.finished_at = _now()
        if result == "cancelled":
            job.status = "cancelled"
            job.error = None
            logger.info("kb job %s cancelled", job_id)
        else:
            job.status = "ready"
            job.error = None
            job.progress_current = job.progress_total
            logger.info("kb job %s ready", job_id)
        await session.commit()
    except KnowledgeError as exc:
        job = await session.get(KbJob, job_id) or job
        await _fail(session, job, await session.get(KbDocument, doc.id), str(exc))
        logger.warning("kb job %s failed: %s", job_id, exc)
    except Exception as exc:  # noqa: BLE001 - worker 不能因单个任务崩溃
        job = await session.get(KbJob, job_id) or job
        await _fail(
            session,
            job,
            await session.get(KbDocument, doc.id),
            "文档入库失败",
        )
        logger.exception("kb job %s unexpected failure: %s", job_id, exc.__class__.__name__)


async def _amain() -> None:
    app = create_app()
    settings: Settings = app.config["AGENT_SETTINGS"]
    await ensure_database_ready(app.state.engine)
    factory = app.state.sessionmaker
    logger.info(
        "kb worker started (poll=%ss stale=%ss)",
        settings.kb_worker_poll_seconds,
        settings.kb_job_stale_seconds,
    )
    while True:
        async with factory() as session:
            try:
                recovered = await recover_stale_jobs(session, settings)
                if recovered:
                    logger.warning("recovered %s stale kb jobs", recovered)
            except Exception:
                logger.exception("failed to recover stale kb jobs")
                await session.rollback()

        job = None
        async with factory() as session:
            try:
                job = await claim_job(session)
            except Exception:
                logger.exception("failed to claim kb job")
                await session.rollback()
            if job is not None:
                try:
                    await process_claimed_job(app, session, job, settings)
                except Exception:
                    logger.exception("kb worker loop error")
                    await session.rollback()

        if job is None:
            await asyncio.sleep(settings.kb_worker_poll_seconds)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    asyncio.run(_amain())


if __name__ == "__main__":
    main()
