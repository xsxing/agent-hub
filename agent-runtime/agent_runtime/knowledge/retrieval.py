"""混合检索：向量腿 + 全文腿 -> RRF -> 配额 -> 可选重排。

向量腿沿用 pgvector 余弦相似度；全文腿用 ``to_tsvector('simple', search_text)``
与 jieba 查询 token 构造的 ``to_tsquery``。两腿用倒数排名融合（RRF），固定分母
归一化后作为候选排序分；再按文档/标题做软配额与正文去重，最后可选地交给
交叉编码器重排。重排未配置或失败都不阻断检索，只降级为融合结果。
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..framework.config import Settings
from .embeddings import EmbeddingProvider, EmbeddingUnavailable
from .lexical import TOKENIZER_VERSION, build_tsquery, tokenize_for_query
from .models import KbChunk, KbDocument
from .rerank import (
    RerankProvider,
    RerankUnavailable,
    build_rerank_input,
    rank_by_scores,
)
from .service import KnowledgeError

ChunkDict = dict[str, Any]
RetrievalMeta = dict[str, Any]

# to_tsvector/to_tsquery 的首参需要 regconfig 类型；显式写成字面量，避免驱动把
# 参数推断成 text 后找不到重载。
_SIMPLE_CONFIG = text("'simple'::regconfig")


def _candidate(
    chunk: KbChunk,
    filename: str,
    *,
    vector_score: float | None = None,
    lexical_score: float | None = None,
) -> ChunkDict:
    return {
        "chunk_id": chunk.id,
        "kb_id": chunk.kb_id,
        "document_id": chunk.document_id,
        "filename": filename,
        "seq": chunk.seq,
        "heading_path": chunk.heading_path,
        "content": chunk.content,
        "score": 0.0,
        "vector_score": None if vector_score is None else float(vector_score),
        "lexical_score": None if lexical_score is None else float(lexical_score),
        "rerank_score": None,
    }


def _content_digest(content: str) -> str:
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()


def rrf_fuse(
    vector_candidates: list[ChunkDict],
    lexical_candidates: list[ChunkDict],
    *,
    k: int,
) -> list[ChunkDict]:
    """按 ``chunk_id`` 合并两腿并计算固定分母归一化的 RRF 分数。

    ``rrf = Σ 1/(k+rank)``，``score = rrf / (2/(k+1))``。固定分母让单腿 rank-1
    最高只有 0.5，避免“唯一候选”被放大成 1.0。返回按 ``score`` 降序的副本。
    """
    merged: dict[Any, ChunkDict] = {}
    contributions: dict[Any, float] = {}
    for leg in (vector_candidates, lexical_candidates):
        for rank, item in enumerate(leg, start=1):
            chunk_id = item["chunk_id"]
            if chunk_id not in merged:
                merged[chunk_id] = dict(item)
                contributions[chunk_id] = 0.0
            else:
                target = merged[chunk_id]
                if item["vector_score"] is not None:
                    target["vector_score"] = item["vector_score"]
                if item["lexical_score"] is not None:
                    target["lexical_score"] = item["lexical_score"]
            contributions[chunk_id] += 1.0 / (k + rank)

    normalizer = 2.0 / (k + 1)
    for chunk_id, item in merged.items():
        item["score"] = contributions[chunk_id] / normalizer
    return sorted(merged.values(), key=lambda item: item["score"], reverse=True)


def apply_diversity(
    candidates: list[ChunkDict],
    *,
    limit: int | None,
    max_per_document: int = 0,
    max_per_heading: int = 0,
) -> list[ChunkDict]:
    """按正文 hash 去重，并应用每文档/每标题软配额。

    正文完全相同的片段只保留排序最靠前者；``max_per_document`` /
    ``max_per_heading`` 为 0 表示不限。配额后不足 ``limit`` 时，按原始融合顺序
    用剩余候选补满；``limit=None`` 时只返回配额内的候选，不补满。
    """
    selected: list[ChunkDict] = []
    chosen_ids: set[Any] = set()
    seen_hashes: set[str] = set()
    document_counts: dict[str, int] = {}
    heading_counts: dict[str, int] = {}

    for candidate in candidates:
        chunk_id = candidate["chunk_id"]
        if chunk_id in chosen_ids:
            continue
        digest = _content_digest(candidate["content"])
        if digest in seen_hashes:
            continue
        document_id = candidate["document_id"]
        if max_per_document > 0 and document_counts.get(document_id, 0) >= max_per_document:
            continue
        heading = candidate.get("heading_path") or ""
        if max_per_heading > 0 and heading_counts.get(heading, 0) >= max_per_heading:
            continue

        selected.append(candidate)
        chosen_ids.add(chunk_id)
        seen_hashes.add(digest)
        document_counts[document_id] = document_counts.get(document_id, 0) + 1
        heading_counts[heading] = heading_counts.get(heading, 0) + 1

    if limit is not None and len(selected) < limit:
        for candidate in candidates:
            if len(selected) >= limit:
                break
            chunk_id = candidate["chunk_id"]
            if chunk_id in chosen_ids:
                continue
            digest = _content_digest(candidate["content"])
            if digest in seen_hashes:
                continue
            selected.append(candidate)
            chosen_ids.add(chunk_id)
            seen_hashes.add(digest)

    return selected


def _meta(
    *,
    mode: str,
    rerank: str,
    score_kind: str,
    exhaustive: bool,
    candidates: int,
) -> RetrievalMeta:
    return {
        "mode": mode,
        "rerank": rerank,
        "score_kind": score_kind,
        "exhaustive": exhaustive,
        "candidates": int(candidates),
    }


def _finalize(candidates: list[ChunkDict], score_kind: str) -> list[ChunkDict]:
    """复制候选项，并在重排时把 ``score`` 换成重排分数。"""
    output: list[ChunkDict] = []
    for candidate in candidates:
        item = dict(candidate)
        if score_kind == "rerank":
            item["score"] = float(item.get("rerank_score") or 0.0)
        output.append(item)
    return output


def _ready_scope(kb_ids: list[str], kb_id: str | None, document_id: str | None = None) -> list[Any]:
    conditions: list[Any] = [KbChunk.kb_id.in_(kb_ids), KbDocument.status == "ready"]
    if kb_id is not None:
        conditions.append(KbChunk.kb_id == kb_id)
    if document_id is not None:
        conditions.append(KbChunk.document_id == document_id)
    return conditions


async def _ready_chunk_count(
    session: AsyncSession,
    kb_ids: list[str],
    kb_id: str | None,
    document_id: str | None = None,
) -> int:
    stmt = (
        select(func.count())
        .select_from(KbChunk)
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(*_ready_scope(kb_ids, kb_id, document_id))
    )
    return int((await session.execute(stmt)).scalar_one())


async def _all_ready_candidates(
    session: AsyncSession,
    kb_ids: list[str],
    kb_id: str | None,
    document_id: str | None = None,
) -> list[ChunkDict]:
    stmt = (
        select(KbChunk, KbDocument.filename)
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(*_ready_scope(kb_ids, kb_id, document_id))
        .order_by(KbChunk.document_id, KbChunk.seq)
    )
    rows = (await session.execute(stmt)).all()
    return [_candidate(chunk, filename) for chunk, filename in rows]


async def _vector_candidates(
    session: AsyncSession,
    vector: list[float],
    kb_ids: list[str],
    kb_id: str | None,
    settings: Settings,
    limit: int,
    document_id: str | None = None,
) -> list[ChunkDict]:
    distance = KbChunk.embedding.cosine_distance(vector)
    cosine = (1 - distance).label("vector_score")
    stmt = (
        select(KbChunk, KbDocument.filename, cosine)
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(*_ready_scope(kb_ids, kb_id, document_id))
        .order_by(distance)
        .limit(limit)
    )
    if settings.kb_search_min_score > 0:
        stmt = stmt.where(cosine >= settings.kb_search_min_score)
    rows = (await session.execute(stmt)).all()
    return [_candidate(chunk, filename, vector_score=score) for chunk, filename, score in rows]


async def _lexical_candidates(
    session: AsyncSession,
    tsquery: str,
    kb_ids: list[str],
    kb_id: str | None,
    limit: int,
    document_id: str | None = None,
) -> list[ChunkDict]:
    if not tsquery:
        return []
    tsv = func.to_tsvector(_SIMPLE_CONFIG, KbChunk.search_text)
    tsq = func.to_tsquery(_SIMPLE_CONFIG, tsquery)
    rank = func.ts_rank_cd(tsv, tsq, 32).label("lexical_score")
    stmt = (
        select(KbChunk, KbDocument.filename, rank)
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(
            *_ready_scope(kb_ids, kb_id, document_id),
            KbChunk.tokenizer_version == TOKENIZER_VERSION,
            tsv.op("@@")(tsq),
        )
        .order_by(rank.desc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [_candidate(chunk, filename, lexical_score=score) for chunk, filename, score in rows]


async def _rerank_candidates(
    query: str,
    candidates: list[ChunkDict],
    limit: int,
    settings: Settings,
    reranker: RerankProvider,
) -> list[ChunkDict]:
    if not candidates:
        return []
    documents = [
        build_rerank_input(item["filename"], item["heading_path"], item["content"])
        for item in candidates
    ]
    scores = await reranker.rerank(query, documents)
    ranked = rank_by_scores(candidates, scores, min_score=settings.rerank_min_score)
    return ranked[:limit]


async def search(
    session: AsyncSession,
    query: str,
    kb_ids: list[str],
    settings: Settings,
    provider: EmbeddingProvider | None,
    *,
    top_k: int | None = None,
    kb_id: str | None = None,
    document_id: str | None = None,
    candidate_limit: int | None = None,
    reranker: RerankProvider | None = None,
) -> tuple[list[ChunkDict], RetrievalMeta]:
    query = (query or "").strip()
    hybrid = settings.kb_hybrid_enabled
    base_mode = "hybrid" if hybrid else "vector"
    base_score_kind = "rrf" if hybrid else "cosine"
    if not query or not kb_ids:
        return [], _meta(
            mode=base_mode,
            rerank="disabled",
            score_kind=base_score_kind,
            exhaustive=False,
            candidates=0,
        )
    if provider is None:
        raise KnowledgeError("知识库未配置 embedding 服务", 503, "embedding_not_configured")
    if kb_id is not None and kb_id not in kb_ids:
        raise KnowledgeError("该知识库未绑定到当前会话", 400, "kb_not_available")

    limit = top_k if isinstance(top_k, int) and 1 <= top_k <= 10 else settings.kb_search_top_k
    candidate = (
        candidate_limit
        if isinstance(candidate_limit, int) and 1 <= candidate_limit <= 100
        else settings.kb_hybrid_candidates
    )
    candidate = max(candidate, limit)

    reranker_available = reranker is not None
    rerank_failed = False
    rerank_mode = "hybrid_rerank" if hybrid else "vector_rerank"

    # 小库穷举：跳过 top-N 召回，全部 ready 切块配额/去重后直接重排。
    threshold = settings.kb_exhaustive_rerank_max_chunks
    if reranker_available and threshold > 0 and reranker is not None:
        total = await _ready_chunk_count(session, kb_ids, kb_id, document_id)
        if total <= threshold:
            all_candidates = await _all_ready_candidates(session, kb_ids, kb_id, document_id)
            diverse = apply_diversity(
                all_candidates,
                limit=None,
                max_per_document=settings.kb_max_chunks_per_document,
                max_per_heading=settings.kb_max_chunks_per_heading,
            )
            try:
                ranked = await _rerank_candidates(query, diverse, limit, settings, reranker)
            except RerankUnavailable:
                rerank_failed = True
            else:
                return _finalize(ranked, "rerank"), _meta(
                    mode=rerank_mode,
                    rerank="applied",
                    score_kind="rerank",
                    exhaustive=True,
                    candidates=len(diverse),
                )

    try:
        vector = (await provider.embed([query]))[0]
    except EmbeddingUnavailable as exc:
        raise KnowledgeError(str(exc), 503, "embedding_unavailable") from None

    vector_limit = candidate if (hybrid or reranker_available) else limit
    vector_candidates = await _vector_candidates(
        session, vector, kb_ids, kb_id, settings, vector_limit, document_id
    )

    if hybrid:
        tsquery = build_tsquery(tokenize_for_query(query, settings.kb_query_top_tokens))
        lexical_candidates = await _lexical_candidates(
            session, tsquery, kb_ids, kb_id, candidate, document_id
        )
        fused = rrf_fuse(vector_candidates, lexical_candidates, k=settings.kb_rrf_k)
    else:
        for item in vector_candidates:
            item["score"] = item["vector_score"] or 0.0
        fused = vector_candidates

    diverse = apply_diversity(
        fused,
        limit=limit,
        max_per_document=settings.kb_max_chunks_per_document,
        max_per_heading=settings.kb_max_chunks_per_heading,
    )[:candidate]

    if reranker_available and not rerank_failed and reranker is not None:
        try:
            ranked = await _rerank_candidates(query, diverse, limit, settings, reranker)
        except RerankUnavailable:
            rerank_failed = True
        else:
            return _finalize(ranked, "rerank"), _meta(
                mode=rerank_mode,
                rerank="applied",
                score_kind="rerank",
                exhaustive=False,
                candidates=len(diverse),
            )

    score_kind = "rrf" if hybrid else "cosine"
    rerank_state = "unavailable" if (reranker_available and rerank_failed) else "disabled"
    return _finalize(diverse[:limit], score_kind), _meta(
        mode=base_mode,
        rerank=rerank_state,
        score_kind=score_kind,
        exhaustive=False,
        candidates=len(diverse),
    )


def format_citations(chunks: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for index, chunk in enumerate(chunks, start=1):
        heading = f"§{chunk['heading_path']}" if chunk.get("heading_path") else ""
        parts.append(
            f"[{index}] 《{chunk['filename']}》{heading}"
            f"（片段 {chunk['seq']}，相关度 {chunk['score']:.2f}）\n"
            f"{chunk['content']}"
        )
    return "\n\n".join(parts)
