"""文档入库：校验 -> 切块 -> embedding -> 写 kb_chunks。

同步执行；embedding 服务不可用时把文档标记为 failed 并抛 503。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid

from sqlalchemy import delete, select

from ..extensions import db
from ..framework.config import Settings
from .chunking import ChunkingError, chunk_text
from .embeddings import EmbeddingProvider, EmbeddingUnavailable
from .models import KbChunk, KbDocument, KnowledgeBase
from .service import KnowledgeError


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def ingest_document(
    kb: KnowledgeBase,
    filename: str,
    data: bytes,
    settings: Settings,
    provider: EmbeddingProvider,
) -> KbDocument:
    if not data:
        raise KnowledgeError("上传文件为空")
    if len(data) > settings.kb_max_document_bytes:
        raise KnowledgeError(
            f"文档超过大小上限（{settings.kb_max_document_bytes} 字节）",
            413,
            "payload_too_large",
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise KnowledgeError("文档必须是 UTF-8 文本（v1 支持 .md/.txt）") from None

    filename = (filename or "document.md").strip() or "document.md"
    if len(filename) > 200:
        filename = filename[:200]
    content_type = (
        "text/markdown" if filename.lower().endswith((".md", ".markdown")) else "text/plain"
    )
    checksum = hashlib.sha256(data).hexdigest()

    existing = db.session.scalars(
        select(KbDocument).where(
            KbDocument.kb_id == kb.id, KbDocument.checksum == checksum
        )
    ).first()
    if existing is not None:
        if existing.status == "ready":
            return existing
        if existing.status == "ingesting":
            raise KnowledgeError("相同文档正在入库中", 409, "document_ingesting")
        # failed：删除后重试
        db.session.delete(existing)
        db.session.commit()

    now = _now()
    doc = KbDocument(
        id=str(uuid.uuid4()),
        kb_id=kb.id,
        filename=filename,
        content_type=content_type,
        content=data,
        size=len(data),
        checksum=checksum,
        status="ingesting",
        error=None,
        chunk_count=0,
        created_at=now,
        updated_at=now,
    )
    db.session.add(doc)
    db.session.commit()

    try:
        chunks = chunk_text(text, settings)
        vectors: list[list[float]] = []
        batch_size = max(1, settings.embedding_batch_size)
        for start in range(0, len(chunks), batch_size):
            batch = chunks[start:start + batch_size]
            vectors.extend(provider.embed([chunk.content for chunk in batch]))
        if len(vectors) != len(chunks):
            raise EmbeddingUnavailable("embedding 返回数量与切块数量不一致")

        for chunk, vector in zip(chunks, vectors):
            db.session.add(
                KbChunk(
                    kb_id=kb.id,
                    document_id=doc.id,
                    seq=chunk.seq,
                    content=chunk.content,
                    char_count=len(chunk.content),
                    heading_path=chunk.heading_path,
                    chunk_metadata={
                        "filename": filename,
                        "heading_path": chunk.heading_path,
                        "seq": chunk.seq,
                    },
                    embedding=vector,
                )
            )
        doc.status = "ready"
        doc.chunk_count = len(chunks)
        doc.error = None
        doc.updated_at = _now()
        db.session.commit()
        return doc
    except ChunkingError as exc:
        _mark_failed(doc)
        raise KnowledgeError(str(exc), 400, "chunking_failed") from None
    except EmbeddingUnavailable as exc:
        _mark_failed(doc)
        raise KnowledgeError(str(exc), 503, "embedding_unavailable") from None
    except KnowledgeError:
        _mark_failed(doc)
        raise
    except Exception:
        _mark_failed(doc)
        raise KnowledgeError("文档入库失败", 502, "ingest_failed") from None


def _mark_failed(doc: KbDocument) -> None:
    db.session.rollback()
    try:
        db.session.execute(
            delete(KbChunk).where(KbChunk.document_id == doc.id)
        )
        row = db.session.get(KbDocument, doc.id)
        if row is not None:
            row.status = "failed"
            row.chunk_count = 0
            row.error = "入库失败，请检查文档或 embedding 服务"
            row.updated_at = _now()
        db.session.commit()
    except Exception:
        db.session.rollback()
