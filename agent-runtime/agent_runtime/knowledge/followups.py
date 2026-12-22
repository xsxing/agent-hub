"""知识库未答问题的关注检查：文档入库后只检查该文档能否明确回答问题。

流程：
1. 找出绑定该知识库且仍处于 ``pending`` 的关注；
2. 用 ``pending`` 关注的问题做检索，范围严格限制在刚入库的文档片段；
3. 将候选片段交给模型做严格判断（只认原文明确给出的答案，不认相关话题）；
4. 首次明确命中时写入证据并把状态改为 ``notified``，重复处理同一文档由
   ``checked_document_ids`` 去重。

判定失败只记录日志，不影响文档入库状态。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..framework.config import Settings
from ..framework.llm import LitellmGateway, LLMConfig, LLMGateway
from . import retrieval
from .embeddings import EmbeddingProvider
from .models import KbAnswerWatch, KbDocument
from .service import KnowledgeError

logger = logging.getLogger(__name__)

_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)

_SYSTEM_PROMPT = """你是一个严格的知识库依据判定器。
只根据提供的候选片段判断：原文是否**明确、直接**回答了用户问题。
- 只有片段本身给出了问题所问的事实/数量/结论时才算 answered=true；
- 只提到相关主题、缺少具体答案（例如只说支持某功能但没给数量）不算；
- 从片段原文中摘录能回答问题的完整句子作为 quote；
- 输出 JSON：{"answered": true|false, "chunk_id": <片段编号或null>, "quote": "..."}。
不要输出 JSON 以外的任何内容。"""


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def resolve_judge_gateway(
    app_config: dict[str, Any] | None,
) -> tuple[LLMGateway, LLMConfig] | None:
    """获取后台判定使用的 LLM 网关；未配置时返回 None。"""
    if app_config and app_config.get("LLM_GATEWAY") is not None:
        return (
            app_config["LLM_GATEWAY"],
            LLMConfig(provider="injected", base_url="", api_key="", model="", temperature=0.0),
        )
    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not api_key:
        return None
    return (
        LitellmGateway(),
        LLMConfig(
            provider="deepseek",
            base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            api_key=api_key,
            model=os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
            temperature=0.0,
        ),
    )


def _build_judge_messages(question: str, chunks: list[dict[str, Any]]) -> list[dict[str, str]]:
    parts = [f"问题：{question}", "", "候选片段："]
    for index, chunk in enumerate(chunks, start=1):
        heading = chunk.get("heading_path") or ""
        filename = chunk.get("filename") or ""
        parts.append(f"[{index}] 文件：{filename}；章节：{heading}\n{chunk.get('content') or ''}")
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def parse_judge_response(content: str) -> dict[str, Any] | None:
    """解析判定 JSON；无法解析时返回 None（按未命中处理）。"""
    text = (content or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    match = _JSON_OBJECT_RE.search(text)
    if match is None:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    answered = data.get("answered") is True
    raw_quote = data.get("quote")
    quote = raw_quote.strip() if isinstance(raw_quote, str) else ""
    chunk_ref = data.get("chunk_id")
    return {
        "answered": answered,
        "quote": quote,
        "chunk_id": chunk_ref,
    }


def _pick_chunk(chunks: list[dict[str, Any]], chunk_ref: Any) -> dict[str, Any]:
    if chunk_ref is not None:
        ref_text = str(chunk_ref)
        for index, chunk in enumerate(chunks, start=1):
            if ref_text in {str(index), str(chunk.get("chunk_id"))}:
                return chunk
    return chunks[0]


def watch_payload(watch: KbAnswerWatch, *, kb_name: str | None = None) -> dict[str, Any]:
    return {
        "id": watch.id,
        "message_id": watch.message_id,
        "kb_id": watch.kb_id,
        "kb_name": kb_name,
        "question": watch.question,
        "status": watch.status,
        "evidence": watch.evidence,
        "created_at": watch.created_at.isoformat() if watch.created_at else None,
        "notified_at": watch.notified_at.isoformat() if watch.notified_at else None,
    }


async def judge_answer(
    gateway: LLMGateway,
    config: LLMConfig,
    question: str,
    chunks: list[dict[str, Any]],
) -> dict[str, Any] | None:
    response = await gateway.chat(_build_judge_messages(question, chunks), None, config)
    return parse_judge_response(response.content or "")


async def check_watches_for_document(
    session: AsyncSession,
    doc: KbDocument,
    settings: Settings,
    *,
    provider: EmbeddingProvider | None,
    app_config: dict[str, Any] | None = None,
    top_k: int = 3,
) -> list[dict[str, Any]]:
    """检查该文档能否回答 pending 关注，返回本次新命中的提醒列表。"""
    judge = resolve_judge_gateway(app_config)
    if judge is None:
        logger.info("answer followups: no LLM gateway configured, skip document %s", doc.id)
        return []
    gateway, config = judge
    watches = list(
        (
            await session.scalars(
                select(KbAnswerWatch).where(
                    KbAnswerWatch.kb_id == doc.kb_id,
                    KbAnswerWatch.status == "pending",
                )
            )
        ).all()
    )
    notified: list[dict[str, Any]] = []
    for watch in watches:
        checked = list(watch.checked_document_ids or [])
        if doc.id in checked:
            continue
        # 先记录已检查文档，保证失败或重复处理都不重复提醒。
        watch.checked_document_ids = [*checked, doc.id]
        watch.updated_at = _now()
        await session.commit()
        try:
            chunks, _meta = await retrieval.search(
                session,
                watch.question,
                [watch.kb_id],
                settings,
                provider,
                top_k=top_k,
                document_id=doc.id,
            )
            if not chunks:
                continue
            outcome = await judge_answer(gateway, config, watch.question, chunks)
            if not outcome or not outcome["answered"]:
                continue
            chosen = _pick_chunk(chunks, outcome.get("chunk_id"))
            quote = outcome.get("quote") or ""
            content = chosen.get("content") or ""
            if not quote:
                quote = content
            evidence = {
                "document_id": doc.id,
                "chunk_id": chosen.get("chunk_id"),
                "seq": chosen.get("seq"),
                "filename": chosen.get("filename") or doc.filename,
                "heading_path": chosen.get("heading_path") or "",
                "quote": quote,
                "content": content,
            }
            watch.status = "notified"
            watch.evidence = evidence
            watch.notified_at = _now()
            watch.updated_at = _now()
            await session.commit()
            notified.append(
                {
                    "watch_id": watch.id,
                    "message_id": watch.message_id,
                    "session_id": watch.session_id,
                    "question": watch.question,
                    "evidence": evidence,
                }
            )
        except KnowledgeError as exc:
            logger.info("answer followups: retrieval skipped for watch %s: %s", watch.id, exc)
        except Exception:  # noqa: BLE001 - 后台判定失败不影响文档入库
            logger.exception("answer followups: judge failed for watch %s", watch.id)
    return notified
