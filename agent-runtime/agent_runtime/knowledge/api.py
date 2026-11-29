"""知识库管理 REST API（``/api/knowledge``）。"""

from __future__ import annotations

from flask import Blueprint, current_app, g, jsonify, request

from ..extensions import db
from . import retrieval
from .embeddings import EmbeddingUnavailable, get_provider
from .ingestion import ingest_document
from .jobs import (
    cancel_job,
    create_jobs,
    list_jobs,
    retry_job,
)
from .jobs import (
    get_job as get_job_payload,
)
from .service import (
    KnowledgeError,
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

bp = Blueprint("knowledge", __name__, url_prefix="/api/knowledge")


@bp.errorhandler(KnowledgeError)
def _knowledge_error(exc: KnowledgeError):
    return jsonify({"error": exc.code, "message": str(exc)}), exc.status


def _settings():
    return current_app.config["AGENT_SETTINGS"]


def _provider():
    settings = _settings()
    try:
        return get_provider(current_app.config, settings)
    except EmbeddingUnavailable as exc:
        raise KnowledgeError(str(exc), 503, "embedding_unavailable") from None


@bp.get("/status")
def knowledge_status():
    settings = _settings()
    try:
        provider = _provider()
        error = None
    except KnowledgeError as exc:
        provider = None
        error = str(exc)
    return jsonify(
        {
            "configured": provider is not None,
            "model": settings.embedding_model,
            "dim": settings.embedding_dim,
            "error": error,
        }
    )


@bp.post("/search")
def search_knowledge_endpoint():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise KnowledgeError("请求体必须是 JSON 对象")

    kb_ids = body.get("kb_ids")
    if not isinstance(kb_ids, list):
        raise KnowledgeError("kb_ids 必须是非空数组")
    if not kb_ids:
        raise KnowledgeError("请至少选择一个知识库")

    query = body.get("query")
    if not isinstance(query, str) or not query.strip():
        raise KnowledgeError("query 必须是非空字符串")
    query = query.strip()

    top_k = body.get("top_k")
    if top_k is not None:
        if isinstance(top_k, bool) or not isinstance(top_k, int):
            raise KnowledgeError("top_k 必须是 1-10 的整数")
        if not 1 <= top_k <= 10:
            raise KnowledgeError("top_k 必须在 1-10 之间")

    kbs = resolve_readable_kb_ids(kb_ids, g.user)
    ids = [kb.id for kb in kbs]

    provider = _provider()
    if provider is None:
        raise KnowledgeError(
            "知识库未配置 embedding 服务（AGENT_EMBEDDING_BASE_URL）",
            503,
            "embedding_not_configured",
        )

    chunks = retrieval.search(query, ids, _settings(), provider, top_k=top_k)
    return jsonify({"query": query, "chunks": chunks})


@bp.get("/bases")
def list_kbs_endpoint():
    return jsonify([kb_payload(kb, g.user) for kb in list_kbs(g.user)])


@bp.post("/bases")
def create_kb_endpoint():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise KnowledgeError("请求体必须是 JSON 对象")
    name = body.get("name")
    description = body.get("description", "")
    visibility = body.get("visibility", "private")
    if not isinstance(name, str):
        raise KnowledgeError("name 必须是字符串")
    if not isinstance(description, str):
        raise KnowledgeError("description 必须是字符串")
    if not isinstance(visibility, str):
        raise KnowledgeError("visibility 必须是字符串")
    kb = create_kb(g.user, name, description, visibility, _settings())
    return jsonify(kb_payload(kb, g.user)), 201


@bp.get("/bases/<kb_id>")
def get_kb_endpoint(kb_id: str):
    kb = require_read(kb_id, g.user)
    docs = documents_for(kb.id)
    return jsonify(kb_payload(kb, g.user, documents=docs))


@bp.patch("/bases/<kb_id>")
def update_kb_endpoint(kb_id: str):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise KnowledgeError("请求体必须是 JSON 对象")
    kb = update_kb(kb_id, g.user, body)
    return jsonify(kb_payload(kb, g.user))


@bp.delete("/bases/<kb_id>")
def delete_kb_endpoint(kb_id: str):
    delete_kb(kb_id, g.user)
    return jsonify({"deleted": True})


@bp.post("/bases/<kb_id>/publish")
def publish_kb_endpoint(kb_id: str):
    kb = publish_kb(kb_id, g.user)
    return jsonify(kb_payload(kb, g.user)), 201


@bp.post("/bases/<kb_id>/documents")
def upload_document_endpoint(kb_id: str):
    kb = require_write(kb_id, g.user)
    uploaded = request.files.get("file")
    if uploaded is None:
        raise KnowledgeError("请使用 multipart 上传 file")
    settings = _settings()
    data = uploaded.stream.read(settings.kb_max_document_bytes + 1)
    if len(data) > settings.kb_max_document_bytes:
        raise KnowledgeError(
            f"文档超过大小上限（{settings.kb_max_document_bytes} 字节）",
            413,
            "payload_too_large",
        )
    provider = _provider()
    if provider is None:
        raise KnowledgeError(
            "知识库未配置 embedding 服务（AGENT_EMBEDDING_BASE_URL）",
            503,
            "embedding_not_configured",
        )
    doc = ingest_document(kb, uploaded.filename or "document.md", data, settings, provider)
    return jsonify(document_payload(doc)), 201


@bp.post("/bases/<kb_id>/documents/jobs")
def upload_document_jobs_endpoint(kb_id: str):
    kb = require_write(kb_id, g.user)
    uploaded = request.files.getlist("files")
    if not uploaded:
        single = request.files.get("file")
        if single is not None:
            uploaded = [single]
    if not uploaded:
        raise KnowledgeError("请使用 multipart 上传 files")
    settings = _settings()
    if len(uploaded) > settings.kb_batch_max_files:
        raise KnowledgeError(
            f"一次最多上传 {settings.kb_batch_max_files} 个文件",
            400,
            "batch_too_many",
        )
    if request.content_length and request.content_length > (
        settings.kb_batch_max_bytes + 1024 * 1024
    ):
        raise KnowledgeError("批量文件总大小超过上限", 413, "payload_too_large")

    files: list[tuple[str, bytes]] = []
    total = 0
    for item in uploaded:
        data = item.stream.read(settings.kb_max_document_bytes + 1)
        if len(data) > settings.kb_max_document_bytes:
            raise KnowledgeError(
                f"文档超过大小上限（{settings.kb_max_document_bytes} 字节）",
                413,
                "payload_too_large",
            )
        total += len(data)
        if total > settings.kb_batch_max_bytes:
            raise KnowledgeError("批量文件总大小超过上限", 413, "payload_too_large")
        files.append((item.filename or "document.md", data))

    result = create_jobs(kb, g.user["id"], files, settings)
    return jsonify(result), 202


@bp.get("/jobs")
def list_jobs_endpoint():
    try:
        limit = int(request.args.get("limit", 20))
        offset = int(request.args.get("offset", 0))
    except ValueError:
        raise KnowledgeError("limit/offset 必须是整数") from None
    items, total = list_jobs(
        g.user,
        status=request.args.get("status"),
        kb_id=request.args.get("kb_id"),
        q=request.args.get("q"),
        limit=limit,
        offset=offset,
    )
    return jsonify(
        {
            "items": items,
            "total": total,
            "limit": max(1, min(limit, 100)),
            "offset": max(0, offset),
        }
    )


@bp.get("/jobs/<job_id>")
def get_job_endpoint(job_id: str):
    return jsonify(get_job_payload(job_id, g.user))


@bp.post("/jobs/<job_id>/retry")
def retry_job_endpoint(job_id: str):
    return jsonify(retry_job(job_id, g.user))


@bp.post("/jobs/<job_id>/cancel")
def cancel_job_endpoint(job_id: str):
    return jsonify(cancel_job(job_id, g.user))


@bp.delete("/bases/<kb_id>/documents/<document_id>")
def delete_document_endpoint(kb_id: str, document_id: str):
    require_write(kb_id, g.user)
    doc = get_document(kb_id, document_id)
    if doc is None:
        raise KnowledgeError("文档不存在", 404, "not_found")
    db.session.delete(doc)
    db.session.commit()
    return jsonify({"deleted": True})
