"""文档入库：格式校验 -> 抽取文本 -> 切块 -> embedding -> 写 kb_chunks。

同步执行；格式/大小错误在创建文档前拒绝，支持格式的解析/embedding 失败
保留一条 failed 文档并清理部分切块。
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
from .parsers import content_type_for, extract_document, validate_file_type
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

    filename = (filename or "document.md").strip() or "document.md"
    if len(filename) > 200:
        filename = filename[:200]
    # 旧版/图片/未知扩展名在创建文档前拒绝，不留下记录
    validate_file_type(filename)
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
        content_type=content_type_for(filename),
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
        extracted = extract_document(filename, data, settings)
        chunks = chunk_text(extracted.text, settings)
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
                        "format": extracted.format,
                    },
                    embedding=vector,
                )
            )
        doc.content_type = extracted.content_type
        doc.status = "ready"
        doc.chunk_count = len(chunks)
        doc.error = None
        doc.updated_at = _now()
        db.session.commit()
        return doc
    except ChunkingError as exc:
        message = str(exc)
        _mark_failed(doc.id, message)
        if "切块数超过上限" in message:
            code = "chunk_limit"
        elif "内容为空" in message or "没有可索引" in message:
            code = "no_text"
        else:
            code = "parse_failed"
        raise KnowledgeError(message, 400, code) from None
    except KnowledgeError as exc:
        _mark_failed(doc.id, str(exc))
        raise
    except EmbeddingUnavailable as exc:
        _mark_failed(doc.id, str(exc))
        raise KnowledgeError(str(exc), 503, "embedding_unavailable") from None
    except Exception:
        _mark_failed(doc.id, "文档入库失败")
        raise KnowledgeError("文档入库失败", 502, "ingest_failed") from None


def _mark_failed(doc_id: str, reason: str) -> None:
    db.session.rollback()
    try:
        db.session.execute(
            delete(KbChunk).where(KbChunk.document_id == doc_id)
        )
        row = db.session.get(KbDocument, doc_id)
        if row is not None:
            row.status = "failed"
            row.chunk_count = 0
            row.error = (reason or "文档入库失败")[:500]
            row.updated_at = _now()
        db.session.commit()
    except Exception:
        db.session.rollback()
