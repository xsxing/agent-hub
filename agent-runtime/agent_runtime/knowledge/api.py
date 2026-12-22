"""知识库管理 REST API（``/api/knowledge``，FastAPI APIRouter）。"""

from __future__ import annotations

from typing import NoReturn

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..extensions import get_session
from ..framework.config import Settings
from . import retrieval
from .embeddings import EmbeddingUnavailable, get_provider
from .followups import check_watches_for_document
from .ingestion import ingest_document
from .jobs import (
    cancel_job,
    create_jobs,
    list_jobs,
    retry_job,
)
from .jobs import get_job as get_job_payload
from .lexical import TOKENIZER_VERSION
from .models import KbChunk
from .rerank import get_reranker
from .service import (
    create_kb,
    delete_kb,
    document_payload,
    documents_for,
    get_document,
    kb_payload,
    list_kbs,
    publish_kb,
    require_read,
    require_write,
    resolve_readable_kb_ids,
    update_kb,
)

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])


def _error(message: str, status: int = 400, code: str = "invalid_knowledge") -> NoReturn:
    raise HTTPException(status_code=status, detail={"code": code, "message": message})


def _settings(request: Request) -> Settings:
    return request.app.config["AGENT_SETTINGS"]


def _provider(request: Request):
    settings = _settings(request)
    try:
        return get_provider(request.app.config, settings)
    except EmbeddingUnavailable as exc:
        _error(str(exc), 503, "embedding_unavailable")


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kb_ids: list[str]
    query: str
    top_k: StrictInt | None = Field(default=None, ge=1, le=10)
    candidate_limit: StrictInt | None = Field(default=None, ge=1, le=100)

    @field_validator("query")
    @classmethod
    def _query_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query 必须是非空字符串")
        return value


class CreateKbBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    description: str = ""
    visibility: str = "private"


class UpdateKbBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    description: str | None = None
    status: str | None = None

    def fields(self) -> dict:
        return {key: value for key, value in self.model_dump().items() if value is not None}


@router.get("/status")
async def knowledge_status(request: Request, session: AsyncSession = Depends(get_session)):
    settings = _settings(request)
    try:
        provider = _provider(request)
        error = None
    except HTTPException as exc:
        provider = None
        detail: dict = exc.detail if isinstance(exc.detail, dict) else {}
        error = detail.get("message")

    # best-effort：词法索引统计失败不影响 embedding 状态接口。
    lexical_index: dict = {
        "tokenizer_version": TOKENIZER_VERSION,
        "stale_chunks": None,
    }
    try:
        stale = (
            await session.execute(
                select(func.count())
                .select_from(KbChunk)
                .where(KbChunk.tokenizer_version != TOKENIZER_VERSION)
            )
        ).scalar_one()
        lexical_index["stale_chunks"] = int(stale)
    except Exception:
        # 统计失败（含连接问题）时尽力回滚，但绝不把状态接口变成 5xx。
        try:
            await session.rollback()
        except Exception:
            pass
        lexical_index["error"] = "unavailable"

    return {
        "configured": provider is not None,
        "model": settings.embedding_model,
        "dim": settings.embedding_dim,
        "error": error,
        "lexical_index": lexical_index,
    }


@router.post("/search")
async def search_knowledge_endpoint(
    body: SearchBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    # 该端点由应用层注入鉴权依赖；这里从 request.state 读取用户。
    user = request.state.user
    if not body.kb_ids:
        _error("请至少选择一个知识库")

    kbs = await resolve_readable_kb_ids(session, body.kb_ids, user)
    ids = [kb.id for kb in kbs]

    settings = _settings(request)
    provider = _provider(request)
    reranker = get_reranker(request.app.config, settings)
    chunks, retrieval_meta = await retrieval.search(
        session,
        body.query,
        ids,
        settings,
        provider,
        top_k=body.top_k,
        candidate_limit=body.candidate_limit,
        reranker=reranker,
    )
    return {"query": body.query, "chunks": chunks, "retrieval": retrieval_meta}


@router.get("/bases")
async def list_kbs_endpoint(request: Request, session: AsyncSession = Depends(get_session)):
    return [
        kb_payload(kb, request.state.user) for kb in await list_kbs(session, request.state.user)
    ]


@router.post("/bases", status_code=201)
async def create_kb_endpoint(
    body: CreateKbBody, request: Request, session: AsyncSession = Depends(get_session)
):
    kb = await create_kb(
        session,
        request.state.user,
        body.name,
        body.description,
        body.visibility,
        _settings(request),
    )
    return kb_payload(kb, request.state.user)


@router.get("/bases/{kb_id}")
async def get_kb_endpoint(
    kb_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    kb = await require_read(session, kb_id, request.state.user)
    docs = await documents_for(session, kb.id)
    return kb_payload(kb, request.state.user, documents=docs)


@router.patch("/bases/{kb_id}")
async def update_kb_endpoint(
    kb_id: str,
    body: UpdateKbBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    kb = await update_kb(session, kb_id, request.state.user, body.fields())
    return kb_payload(kb, request.state.user)


@router.delete("/bases/{kb_id}")
async def delete_kb_endpoint(
    kb_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    await delete_kb(session, kb_id, request.state.user)
    return {"deleted": True}


@router.post("/bases/{kb_id}/publish", status_code=201)
async def publish_kb_endpoint(
    kb_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    kb = await publish_kb(session, kb_id, request.state.user)
    return kb_payload(kb, request.state.user)


@router.post("/bases/{kb_id}/documents", status_code=201)
async def upload_document_endpoint(
    kb_id: str,
    request: Request,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
):
    kb = await require_write(session, kb_id, request.state.user)
    settings = _settings(request)
    data = await file.read(settings.kb_max_document_bytes + 1)
    if not data:
        _error("上传文件为空")
    if len(data) > settings.kb_max_document_bytes:
        _error(
            f"文档超过大小上限（{settings.kb_max_document_bytes} 字节）",
            413,
            "payload_too_large",
        )
    provider = _provider(request)
    if provider is None:
        _error(
            "知识库未配置 embedding 服务（AGENT_EMBEDDING_BASE_URL）",
            503,
            "embedding_not_configured",
        )

    async def on_ready(doc) -> None:
        await check_watches_for_document(
            session,
            doc,
            settings,
            provider=provider,
            app_config=request.app.config,
        )

    doc = await ingest_document(
        session,
        kb,
        file.filename or "document.md",
        data,
        settings,
        provider,
        on_ready=on_ready,
    )
    return document_payload(doc)


@router.post("/bases/{kb_id}/documents/jobs", status_code=202)
async def upload_document_jobs_endpoint(
    kb_id: str,
    request: Request,
    files: list[UploadFile] = File(default=[]),
    file: UploadFile | None = File(default=None),
    session: AsyncSession = Depends(get_session),
):
    kb = await require_write(session, kb_id, request.state.user)
    uploaded = list(files)
    if not uploaded and file is not None:
        uploaded = [file]
    if not uploaded:
        _error("请使用 multipart 上传 files")
    settings = _settings(request)
    if len(uploaded) > settings.kb_batch_max_files:
        _error(
            f"一次最多上传 {settings.kb_batch_max_files} 个文件",
            400,
            "batch_too_many",
        )
    content_length = request.headers.get("content-length")
    if (
        content_length
        and content_length.isdigit()
        and int(content_length) > (settings.kb_batch_max_bytes + 1024 * 1024)
    ):
        _error("批量文件总大小超过上限", 413, "payload_too_large")

    payload: list[tuple[str, bytes]] = []
    total = 0
    for item in uploaded:
        data = await item.read(settings.kb_max_document_bytes + 1)
        if len(data) > settings.kb_max_document_bytes:
            _error(
                f"文档超过大小上限（{settings.kb_max_document_bytes} 字节）",
                413,
                "payload_too_large",
            )
        total += len(data)
        if total > settings.kb_batch_max_bytes:
            _error("批量文件总大小超过上限", 413, "payload_too_large")
        payload.append((item.filename or "document.md", data))

    return await create_jobs(session, kb, request.state.user["id"], payload, settings)


@router.get("/jobs")
async def list_jobs_endpoint(
    request: Request,
    status: str | None = Query(default=None),
    kb_id: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=20),
    offset: int = Query(default=0),
    session: AsyncSession = Depends(get_session),
):
    items, total = await list_jobs(
        session,
        request.state.user,
        status=status,
        kb_id=kb_id,
        q=q,
        limit=limit,
        offset=offset,
    )
    return {
        "items": items,
        "total": total,
        "limit": max(1, min(limit, 100)),
        "offset": max(0, offset),
    }


@router.get("/jobs/{job_id}")
async def get_job_endpoint(
    job_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    return await get_job_payload(session, job_id, request.state.user)


@router.post("/jobs/{job_id}/retry")
async def retry_job_endpoint(
    job_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    return await retry_job(session, job_id, request.state.user)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job_endpoint(
    job_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    return await cancel_job(session, job_id, request.state.user)


@router.delete("/bases/{kb_id}/documents/{document_id}")
async def delete_document_endpoint(
    kb_id: str,
    document_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    await require_write(session, kb_id, request.state.user)
    doc = await get_document(session, kb_id, document_id)
    if doc is None:
        _error("文档不存在", 404, "not_found")
    await session.delete(doc)
    await session.commit()
    return {"deleted": True}
