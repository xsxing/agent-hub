"""引用强制校验：从知识库/联网搜索结果提取来源并校验最终回答引用。

约定沿用现有 prompt 与工具输出格式：
- 知识库（``search_knowledge``）工具返回 ``[n] 《文件名》§标题…``，回答使用编号
  引用（接受 ``[n]``、``【n】``、``[1,2]`` / ``[1-2]``，也接受 ``《文件名》``）；
- 联网搜索（``web_search`` / ``read_url``）工具返回原始 URL，回答使用该 URL
  （通常为 Markdown 链接）；匹配必须使用工具实际返回的 URL，编造的 URL 不算引用。

校验模式（``Settings.citation_mode``）：
- ``off``：不校验；
- ``warn``（默认）：校验并记录 ``citations`` 元数据与 ``citations_missing`` 事件，
  不修改回答（保持既有接口行为）；
- ``strict``：缺少引用时先追加一次纠正指令重试（``citation_retries`` 控制次数），
  重试后仍缺少则追加明确的中文提示并记录事件。
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import AgentEvent
from .session_text import sanitize_plain_text

CITATIONS_MISSING_WARNING = (
    "\n\n[引用校验] 回答中未检测到与检索来源匹配的引用，相关内容可能未基于检索结果。"
)

_MARKER_RE = re.compile(r"(?:\[|【)\s*(\d+(?:\s*(?:[-–~,，、])\s*\d+)*)\s*(?:\]|】)")
_RANGE_RE = re.compile(r"^(\d+)\s*[-–~]\s*(\d+)$")


@dataclass(frozen=True)
class CitationSource:
    """一条可供回答引用的来源。"""

    tool: str
    index: int | None = None
    label: str = ""
    filename: str | None = None
    title: str | None = None
    url: str | None = None


@dataclass(frozen=True)
class CitationCheckResult:
    """一次引用校验的结果；可序列化进 diagnostics/payload。"""

    required: bool
    ok: bool
    missing: list[str] = field(default_factory=list)
    cited: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    retried: bool = False

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "required": self.required,
            "ok": self.ok,
            "missing": list(self.missing),
            "cited": list(self.cited),
            "sources": list(self.sources),
            "retried": self.retried,
        }
        return payload


def extract_citation_sources(tool_name: str, observation: Any) -> list[CitationSource]:
    """从工具观察的 meta 提取引用来源；失败/无来源返回空列表。"""
    if not getattr(observation, "ok", False):
        return []
    meta = getattr(observation, "meta", None)
    if not isinstance(meta, dict):
        return []
    sources: list[CitationSource] = []
    if tool_name == "search_knowledge":
        chunks = meta.get("chunks")
        if isinstance(chunks, list):
            for index, chunk in enumerate(chunks, start=1):
                if not isinstance(chunk, dict):
                    continue
                filename = str(chunk.get("filename") or "").strip() or None
                label = f"[{index}] {filename}" if filename else f"[{index}]"
                sources.append(
                    CitationSource(
                        tool="search_knowledge",
                        index=index,
                        label=label,
                        filename=filename,
                    )
                )
    elif tool_name == "web_search":
        results = meta.get("results")
        if isinstance(results, list):
            for index, item in enumerate(results, start=1):
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "").strip() or None
                title = str(item.get("title") or "").strip() or None
                label = url or title or f"[{index}]"
                sources.append(
                    CitationSource(
                        tool="web_search",
                        index=index,
                        label=label,
                        title=title,
                        url=url,
                    )
                )
    elif tool_name == "read_url":
        url = str(meta.get("url") or "").strip() or None
        title = str(meta.get("title") or "").strip() or None
        if url:
            sources.append(
                CitationSource(
                    tool="read_url",
                    label=url,
                    title=title,
                    url=url,
                )
            )
    return sources


def _extract_marker_numbers(reply: str) -> set[int]:
    numbers: set[int] = set()
    for match in _MARKER_RE.finditer(reply or ""):
        raw = match.group(1)
        for part in re.split(r"[，、,]", raw):
            part = part.strip()
            if not part:
                continue
            range_match = _RANGE_RE.match(part)
            if range_match:
                start, end = int(range_match.group(1)), int(range_match.group(2))
                if 0 < start <= end and end - start <= 50:
                    numbers.update(range(start, end + 1))
                continue
            if part.isdigit():
                numbers.add(int(part))
    return numbers


def _is_source_cited(
    source: CitationSource,
    reply: str,
    marker_numbers: set[int],
) -> bool:
    if source.tool == "search_knowledge":
        if source.index is not None and source.index in marker_numbers:
            return True
        if source.filename and (f"《{source.filename}》" in reply or source.filename in reply):
            return True
        return False
    if source.url:
        # 联网来源必须使用工具返回的原始 URL；去掉可能尾随的标点再匹配。
        url = source.url.strip().rstrip("/")
        normalized_reply = reply.replace(source.url, url)
        return bool(url) and url in normalized_reply
    return False


def check_citations(
    reply: str,
    sources: list[CitationSource] | tuple[CitationSource, ...],
    *,
    required: bool,
) -> CitationCheckResult:
    """校验回答是否引用了返回的来源。"""
    labels = [source.label or source.url or f"[{source.index}]" for source in sources]
    if not required:
        return CitationCheckResult(
            required=False,
            ok=True,
            missing=[],
            cited=[],
            sources=labels,
        )
    if not sources:
        return CitationCheckResult(
            required=True,
            ok=False,
            missing=["未获取到可引用的来源"],
            cited=[],
            sources=[],
        )
    marker_numbers = _extract_marker_numbers(reply)
    cited = [
        source.label or source.url or f"[{source.index}]"
        for source in sources
        if _is_source_cited(source, reply or "", marker_numbers)
    ]
    ok = bool(cited)
    missing = [] if ok else list(labels)
    return CitationCheckResult(
        required=True,
        ok=ok,
        missing=missing,
        cited=cited,
        sources=labels,
    )


def citation_correction_instruction(
    sources: list[CitationSource] | tuple[CitationSource, ...],
) -> str:
    """构造 strict 模式的纠正指令（作为 HumanMessage 追加给模型）。"""
    lines = [
        "上一轮回答缺少可核验的来源引用，请保留原有结论并补充引用后重新输出完整答案：",
        "- 知识库来源必须使用工具返回的编号引用（例如 [1]）；",
        "- 联网搜索来源必须使用工具返回的原始 URL（以 Markdown 链接呈现）；",
        "- 不得编造引用编号、URL、标题或来源。",
        "可引用的来源：",
    ]
    for source in sources:
        lines.append(f"- {source.label or source.url or source.index}")
    return "\n".join(lines)


__all__ = [
    "CITATIONS_MISSING_WARNING",
    "CitationCheckResult",
    "CitationSource",
    "check_citations",
    "citation_correction_instruction",
    "extract_citation_sources",
]


# ---------------------------------------------------------------------------
# 知识库引用元数据（供消息历史、导出与公开分享渲染/引用跳转）
# ---------------------------------------------------------------------------

KNOWLEDGE_TOOL_NAME = "search_knowledge"
MAX_CITATION_CONTENT = 1200


def normalize_citations(raw_chunks: Any) -> list[dict[str, Any]]:
    """把检索片段归一化为 [{index, filename, heading_path, seq, content, score}]。"""
    if not isinstance(raw_chunks, list):
        return []
    result: list[dict[str, Any]] = []
    for chunk in raw_chunks:
        if not isinstance(chunk, dict):
            continue
        filename = sanitize_plain_text(chunk.get("filename"), max_chars=200).strip()
        heading_path = sanitize_plain_text(chunk.get("heading_path"), max_chars=300).strip()
        content = sanitize_plain_text(chunk.get("content"), max_chars=MAX_CITATION_CONTENT).strip()
        if not filename and not content:
            continue
        seq = chunk.get("seq")
        score = chunk.get("score")
        item: dict[str, Any] = {
            "index": len(result) + 1,
            "filename": filename,
            "heading_path": heading_path,
            "seq": seq if isinstance(seq, int) and not isinstance(seq, bool) else None,
            "content": content,
            "score": (
                round(float(score), 4)
                if isinstance(score, (int, float)) and not isinstance(score, bool)
                else None
            ),
        }
        result.append(item)
    return result


def citations_from_event_payload(payload: Any) -> list[dict[str, Any]]:
    """从 tool_result 事件 payload 提取知识库引用；非知识工具返回空列表。"""
    if not isinstance(payload, dict):
        return []
    if payload.get("kind") not in (None, "tool_result"):
        return []
    if payload.get("tool_name") != KNOWLEDGE_TOOL_NAME:
        return []
    meta = payload.get("meta")
    if not isinstance(meta, dict):
        return []
    return normalize_citations(meta.get("chunks"))


async def load_citation_batches(
    session: AsyncSession,
    session_id: str,
    *,
    since: dt.datetime | None = None,
) -> list[tuple[dt.datetime, list[dict[str, Any]]]]:
    """按事件顺序返回 (created_at, citations) 批次；``since`` 可限定时间下界。"""
    conditions = [
        AgentEvent.session_id == session_id,
        AgentEvent.kind == "tool_result",
    ]
    if since is not None:
        conditions.append(AgentEvent.created_at >= since)
    rows = (
        await session.scalars(select(AgentEvent).where(*conditions).order_by(AgentEvent.id))
    ).all()
    batches: list[tuple[dt.datetime, list[dict[str, Any]]]] = []
    for row in rows:
        citations = citations_from_event_payload(row.payload)
        if citations:
            created = row.created_at or dt.datetime.min.replace(tzinfo=dt.UTC)
            batches.append((created, citations))
    return batches


def attach_citations(
    messages: list[dict[str, Any]],
    batches: list[tuple[dt.datetime, list[dict[str, Any]]]],
) -> dict[int, list[dict[str, Any]]]:
    """把引用批次归属到 assistant 消息 id。

    规则：每条工具结果事件归属到时间上不早于它的第一条 assistant 消息；
    若之后没有 assistant（例如仍在运行或数据被截断），归属到最近的
    assistant 消息。同一条消息收到多批来源时按出现顺序合并并重新编号，
    保证前端锚点 id 唯一。
    """
    if not messages or not batches:
        return {}
    assistants = [
        row for row in messages if row.get("role") == "assistant" and row.get("id") is not None
    ]
    if not assistants:
        return {}
    collected: dict[int, list[dict[str, Any]]] = {}
    for created_at, citations in sorted(batches, key=lambda pair: pair[0]):
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=dt.UTC)
        target = None
        for row in assistants:
            row_time = row.get("created_at")
            if isinstance(row_time, str):
                try:
                    row_time = dt.datetime.fromisoformat(row_time)
                except ValueError:
                    row_time = None
            if isinstance(row_time, dt.datetime):
                if row_time.tzinfo is None:
                    row_time = row_time.replace(tzinfo=dt.UTC)
                if row_time >= created_at:
                    target = row
                    break
        if target is None:
            target = assistants[-1]
        collected.setdefault(int(target["id"]), []).extend(citations)

    merged: dict[int, list[dict[str, Any]]] = {}
    for message_id, items in collected.items():
        seen: set[tuple[str, Any, str]] = set()
        normalized: list[dict[str, Any]] = []
        for item in items:
            key = (
                str(item.get("filename") or ""),
                item.get("seq"),
                str(item.get("content") or ""),
            )
            if key in seen:
                continue
            seen.add(key)
            copy = dict(item)
            copy["index"] = len(normalized) + 1
            normalized.append(copy)
        if normalized:
            merged[message_id] = normalized
    return merged
