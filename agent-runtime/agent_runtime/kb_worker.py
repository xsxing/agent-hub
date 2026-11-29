"""知识库异步入库 worker。

独立进程（``python -m agent_runtime.kb_worker``），不暴露端口，不阻塞 agent-runtime/gateway
启动。循环领取 queued 任务，调用共享的 ``process_document``；embedding 不可用时
任务失败并记录原因，worker 继续运行。
"""

from __future__ import annotations

import datetime as dt
import logging
import time

from sqlalchemy import delete

from .app import create_app
from .extensions import db
from .framework.config import Settings
from .knowledge.embeddings import get_provider
from .knowledge.ingestion import process_document
from .knowledge.jobs import claim_job, recover_stale_jobs
from .knowledge.models import KbChunk, KbDocument, KbJob
from .knowledge.service import KnowledgeError

logger = logging.getLogger(__name__)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _fail(job: KbJob, doc: KbDocument | None, message: str) -> None:
    job.status = "failed"
    job.error = message[:500]
    job.finished_at = _now()
    if doc is not None:
        db.session.execute(delete(KbChunk).where(KbChunk.document_id == doc.id))
        doc.status = "failed"
        doc.error = message[:500]
        doc.chunk_count = 0
        doc.updated_at = _now()
    db.session.commit()


def process_claimed_job(app, job: KbJob, settings: Settings) -> None:
    """处理一个已领取（running）的任务；所有结果落库，不向调用方抛业务错误。"""
    job_id = job.id
    doc = db.session.get(KbDocument, job.document_id)
    if doc is None:
        _fail(job, None, "文档不存在")
        return

    provider = get_provider(app.config, settings)
    if provider is None:
        _fail(job, doc, "知识库未配置 embedding 服务")
        return

    def on_progress(done: int, total: int) -> None:
        job.progress_current = done
        job.progress_total = total
        db.session.commit()

    def cancel_check() -> bool:
        db.session.refresh(job)
        return bool(job.cancel_requested)

    try:
        result = process_document(
            doc,
            settings,
            provider,
            on_progress=on_progress,
            cancel_check=cancel_check,
        )
        job = db.session.get(KbJob, job_id) or job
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
        db.session.commit()
    except KnowledgeError as exc:
        job = db.session.get(KbJob, job_id) or job
        _fail(job, db.session.get(KbDocument, doc.id), str(exc))
        logger.warning("kb job %s failed: %s", job_id, exc)
    except Exception as exc:  # noqa: BLE001 - worker 不能因单个任务崩溃
        job = db.session.get(KbJob, job_id) or job
        _fail(job, db.session.get(KbDocument, doc.id), "文档入库失败")
        logger.exception("kb job %s unexpected failure: %s", job_id, exc.__class__.__name__)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    app = create_app()
    with app.app_context():
        settings = app.config["AGENT_SETTINGS"]
        logger.info(
            "kb worker started (poll=%ss stale=%ss)",
            settings.kb_worker_poll_seconds,
            settings.kb_job_stale_seconds,
        )
        while True:
            try:
                recovered = recover_stale_jobs(settings)
                if recovered:
                    logger.warning("recovered %s stale kb jobs", recovered)
            except Exception:
                logger.exception("failed to recover stale kb jobs")
                db.session.rollback()

            try:
                job = claim_job()
            except Exception:
                logger.exception("failed to claim kb job")
                db.session.rollback()
                job = None

            if job is None:
                time.sleep(settings.kb_worker_poll_seconds)
                continue

            try:
                process_claimed_job(app, job, settings)
            except Exception:
                logger.exception("kb worker loop error")
                db.session.rollback()
                time.sleep(settings.kb_worker_poll_seconds)


if __name__ == "__main__":
    main()
