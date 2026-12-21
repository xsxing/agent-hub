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

import re
from dataclasses import dataclass, field
from typing import Any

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
