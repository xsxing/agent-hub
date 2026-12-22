"""文档入库：校验 -> 抽取 -> 切块 -> embedding -> 写 kb_chunks（全异步）。"""

from __future__ import annotations

import datetime as dt
import hashlib
import inspect
import logging
import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from ..framework.config import Settings
from .chunking import ChunkingError, chunk_text
from .embeddings import EmbeddingProvider, EmbeddingUnavailable
from .lexical import TOKENIZER_VERSION, tokenize_for_index
from .models import KbChunk, KbDocument, KnowledgeBase
from .parsers import content_type_for, extract_document, validate_file_type
from .service import KnowledgeError

logger = logging.getLogger(__name__)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def _maybe_await(value):
    if inspect.isawaitable(value):
        return await value
    return value


def validate_upload(filename: str, data: bytes, settings: Settings) -> tuple[str, str, str]:
    """校验大小/扩展名并返回 (filename, checksum, content_type)；不写库。"""
    if not data:
        raise KnowledgeError("上传文件为空")
    if len(data) > settings.kb_max_document_bytes:
        raise KnowledgeError(
            f"文档超过大小上限（{settings.kb_max_document_bytes} 字节）",
            413,
            "payload_too_large",
        )
    filename = (filename or "document.md").strip() or "document.md"
    if len(filename) > 200:
        filename = filename[:200]
    validate_file_type(filename)
    checksum = hashlib.sha256(data).hexdigest()
    return filename, checksum, content_type_for(filename)


async def find_existing(session: AsyncSession, kb_id: str, checksum: str) -> KbDocument | None:
    return (
        await session.scalars(
            select(KbDocument).where(KbDocument.kb_id == kb_id, KbDocument.checksum == checksum)
        )
    ).first()


def build_document(
    kb: KnowledgeBase,
    filename: str,
    checksum: str,
    content_type: str,
    data: bytes,
    *,
    status: str,
) -> KbDocument:
    """构造文档 ORM（不 add/commit），供同步/异步创建。"""
    now = _now()
    return KbDocument(
        id=str(uuid.uuid4()),
        kb_id=kb.id,
        filename=filename,
        content_type=content_type,
        content=data,
        size=len(data),
        checksum=checksum,
        status=status,
        error=None,
        chunk_count=0,
        created_at=now,
        updated_at=now,
    )


async def ingest_document(
    session: AsyncSession,
    kb: KnowledgeBase,
    filename: str,
    data: bytes,
    settings: Settings,
    provider: EmbeddingProvider,
    *,
    on_ready=None,
) -> KbDocument:
    """同步上传路径：校验、查重、入库并完成切块。"""
    filename, checksum, content_type = await run_in_threadpool(
        validate_upload, filename, data, settings
    )
    existing = await find_existing(session, kb.id, checksum)
    if existing is not None:
        if existing.status == "ready":
            return existing
        if existing.status in ("ingesting", "queued"):
            raise KnowledgeError("相同文档正在入库中", 409, "document_ingesting")
        await session.delete(existing)
        await session.commit()

    doc = build_document(kb, filename, checksum, content_type, data, status="ingesting")
    session.add(doc)
    await session.commit()
    await process_document(session, doc, settings, provider, on_ready=on_ready)
    return doc


async def process_document(
    session: AsyncSession,
    doc: KbDocument,
    settings: Settings,
    provider: EmbeddingProvider,
    *,
    on_progress=None,
    cancel_check=None,
    on_ready=None,
) -> str:
    """处理一个已存在的文档；返回 ``ready`` 或 ``cancelled``。

    失败时文档置为 failed 并抛 ``KnowledgeError``；取消时清理切块、文档置为
    cancelled。``on_progress(done, total)`` 由 worker 用来提交任务进度。
    """
    # 重试/重新处理前清理旧切块
    await session.execute(delete(KbChunk).where(KbChunk.document_id == doc.id))
    doc.status = "ingesting"
    doc.error = None
    doc.chunk_count = 0
    doc.updated_at = _now()
    await session.commit()

    try:
        extracted = await run_in_threadpool(extract_document, doc.filename, doc.content, settings)
        chunks = await run_in_threadpool(chunk_text, extracted.text, settings)
        doc.content_type = extracted.content_type
        total = len(chunks)
        if on_progress is not None:
            await _maybe_await(on_progress(0, total))
        else:
            await session.commit()

        batch_size = max(1, settings.embedding_batch_size)
        done = 0
        for start in range(0, total, batch_size):
            if cancel_check is not None and await _maybe_await(cancel_check()):
                await _cancel_document(session, doc.id)
                return "cancelled"
            batch = chunks[start : start + batch_size]
            vectors = await provider.embed([chunk.content for chunk in batch])
            if len(vectors) != len(batch):
                raise EmbeddingUnavailable("embedding 返回数量与切块数量不一致")
            for chunk, vector in zip(batch, vectors, strict=True):
                session.add(
                    KbChunk(
                        kb_id=doc.kb_id,
                        document_id=doc.id,
                        seq=chunk.seq,
                        content=chunk.content,
                        char_count=len(chunk.content),
                        heading_path=chunk.heading_path,
                        search_text=tokenize_for_index(f"{chunk.heading_path}\n{chunk.content}"),
                        tokenizer_version=TOKENIZER_VERSION,
                        chunk_metadata={
                            "filename": doc.filename,
                            "heading_path": chunk.heading_path,
                            "seq": chunk.seq,
                            "format": extracted.format,
                        },
                        embedding=vector,
                    )
                )
            done += len(batch)
            if on_progress is not None:
                await _maybe_await(on_progress(done, total))
            else:
                await session.commit()

        doc.status = "ready"
        doc.chunk_count = total
        doc.error = None
        doc.updated_at = _now()
        await session.commit()
        if on_ready is not None:
            try:
                await _maybe_await(on_ready(doc))
            except Exception:  # noqa: BLE001 - 入库后检查不影响文档 ready 状态
                logger.exception("document ready hook failed for %s", doc.id)
        return "ready"
    except ChunkingError as exc:
        message = str(exc)
        await _mark_failed(session, doc.id, message)
        if "切块数超过上限" in message:
            code = "chunk_limit"
        elif "内容为空" in message or "没有可索引" in message:
            code = "no_text"
        else:
            code = "parse_failed"
        raise KnowledgeError(message, 400, code) from None
    except EmbeddingUnavailable as exc:
        await _mark_failed(session, doc.id, str(exc))
        raise KnowledgeError(str(exc), 503, "embedding_unavailable") from None
    except KnowledgeError as exc:
        await _mark_failed(session, doc.id, str(exc))
        raise
    except Exception:
        await _mark_failed(session, doc.id, "文档入库失败")
        raise KnowledgeError("文档入库失败", 502, "ingest_failed") from None


async def _mark_failed(session: AsyncSession, doc_id: str, reason: str) -> None:
    await session.rollback()
    try:
        await session.execute(delete(KbChunk).where(KbChunk.document_id == doc_id))
        row = await session.get(KbDocument, doc_id)
        if row is not None:
            row.status = "failed"
            row.chunk_count = 0
            row.error = (reason or "文档入库失败")[:500]
            row.updated_at = _now()
        await session.commit()
    except Exception:
        await session.rollback()


async def _cancel_document(session: AsyncSession, doc_id: str) -> None:
    await session.rollback()
    try:
        await session.execute(delete(KbChunk).where(KbChunk.document_id == doc_id))
        row = await session.get(KbDocument, doc_id)
        if row is not None:
            row.status = "cancelled"
            row.chunk_count = 0
            row.error = None
            row.updated_at = _now()
        await session.commit()
    except Exception:
        await session.rollback()
