"""pgvector 检索与引用格式化。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..framework.config import Settings
from .embeddings import EmbeddingProvider, EmbeddingUnavailable
from .models import KbChunk, KbDocument
from .service import KnowledgeError


async def search(
    session: AsyncSession,
    query: str,
    kb_ids: list[str],
    settings: Settings,
    provider: EmbeddingProvider | None,
    *,
    top_k: int | None = None,
    kb_id: str | None = None,
) -> list[dict[str, Any]]:
    query = (query or "").strip()
    if not query or not kb_ids:
        return []
    if provider is None:
        raise KnowledgeError("知识库未配置 embedding 服务", 503, "embedding_not_configured")
    if kb_id is not None and kb_id not in kb_ids:
        raise KnowledgeError("该知识库未绑定到当前会话", 400, "kb_not_available")

    try:
        vector = (await provider.embed([query]))[0]
    except EmbeddingUnavailable as exc:
        raise KnowledgeError(str(exc), 503, "embedding_unavailable") from None

    limit = top_k if isinstance(top_k, int) and 1 <= top_k <= 10 else settings.kb_search_top_k
    distance = KbChunk.embedding.cosine_distance(vector)
    score = 1 - distance
    stmt = (
        select(KbChunk, KbDocument.filename, score.label("score"))
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(KbChunk.kb_id.in_(kb_ids), KbDocument.status == "ready")
        .order_by(distance)
        .limit(limit)
    )
    if kb_id is not None:
        stmt = stmt.where(KbChunk.kb_id == kb_id)
    if settings.kb_search_min_score > 0:
        stmt = stmt.where(score >= settings.kb_search_min_score)

    rows = (await session.execute(stmt)).all()
    return [
        {
            "chunk_id": chunk.id,
            "kb_id": chunk.kb_id,
            "document_id": chunk.document_id,
            "filename": filename,
            "seq": chunk.seq,
            "heading_path": chunk.heading_path,
            "content": chunk.content,
            "score": float(score),
        }
        for chunk, filename, score in rows
    ]


def format_citations(chunks: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for index, chunk in enumerate(chunks, start=1):
        heading = f"§{chunk['heading_path']}" if chunk.get("heading_path") else ""
        parts.append(
            f"[{index}] 《{chunk['filename']}》{heading}"
            f"（片段 {chunk['seq']}，相似度 {chunk['score']:.2f}）\n"
            f"{chunk['content']}"
        )
    return "\n\n".join(parts)
