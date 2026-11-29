"""中文友好的文档切块：先按 Markdown 标题分节，再按段落/句子/窗口切分。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..framework.config import Settings

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_SENTENCE = re.compile(r"(?<=[。！？!?；;])")


class ChunkingError(ValueError):
    """文档无法切块（过大/为空）。"""


@dataclass(frozen=True)
class Chunk:
    content: str
    heading_path: str
    seq: int


def chunk_text(text: str, settings: Settings) -> list[Chunk]:
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise ChunkingError("文档内容为空")

    chunks: list[Chunk] = []
    for heading_path, section in _sections(normalized):
        for content in _pack(section, settings):
            chunks.append(
                Chunk(content=content, heading_path=heading_path, seq=len(chunks))
            )
            if len(chunks) > settings.kb_max_chunks:
                raise ChunkingError(
                    f"文档切块数超过上限（{settings.kb_max_chunks}），请拆分文件"
                )
    if not chunks:
        raise ChunkingError("文档没有可索引的正文")
    return chunks


def _sections(text: str) -> list[tuple[str, str]]:
    """按标题层级返回 (heading_path, 正文)；标题行本身不进入正文。"""
    sections: list[tuple[str, str]] = []
    stack: list[tuple[int, str]] = []
    current: list[str] = []
    heading_path = ""

    def flush() -> None:
        body = "\n".join(current).strip()
        if body:
            sections.append((heading_path, body))
        current.clear()

    for line in text.splitlines():
        match = _HEADING.match(line)
        if match:
            flush()
            level = len(match.group(1))
            title = match.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            heading_path = " > ".join(item for _, item in stack)
        else:
            current.append(line)
    flush()
    return sections


def _pack(section: str, settings: Settings) -> list[str]:
    limit = max(1, settings.kb_chunk_chars)
    overlap = max(0, min(settings.kb_chunk_overlap, limit - 1))
    step = max(1, limit - overlap)

    blocks: list[str] = []
    for paragraph in re.split(r"\n{2,}", section):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= limit:
            blocks.append(paragraph)
            continue
        for sentence in _split_sentences(paragraph):
            if len(sentence) <= limit:
                blocks.append(sentence)
            else:
                blocks.extend(_windows(sentence, limit, step))

    packed: list[str] = []
    current = ""
    for block in blocks:
        candidate = f"{current}\n\n{block}".strip() if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            packed.append(current)
        # 单个 block 已在上面拆到 limit 内，这里直接作为新 chunk 起点
        current = block
        if len(current) >= limit:
            packed.append(current)
            current = ""
    if current:
        packed.append(current)
    return [item.strip() for item in packed if item.strip()]


def _split_sentences(text: str) -> list[str]:
    return [item.strip() for item in _SENTENCE.split(text) if item.strip()]


def _windows(text: str, limit: int, step: int) -> list[str]:
    return [
        text[start:start + limit].strip()
        for start in range(0, len(text), step)
        if text[start:start + limit].strip()
    ]
