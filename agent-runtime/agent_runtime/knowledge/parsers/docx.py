"""DOCX 抽取：按正文顺序保留标题层级与表格。"""

from __future__ import annotations

import io
import re

from docx import Document
from docx.document import Document as _Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

from ...framework.config import Settings
from .base import ensure_text, fail

_HEADING = re.compile(r"^(?:Heading|标题)\s*([1-6])$", re.IGNORECASE)


def _iter_blocks(document):
    body = document.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, document)
        elif isinstance(child, CT_Tbl):
            yield Table(child, document)


def _heading_level(paragraph: Paragraph) -> int | None:
    style = paragraph.style.name if paragraph.style is not None else ""
    if style.strip().lower() in ("title", "标题"):
        return 1
    match = _HEADING.match(style.strip())
    return int(match.group(1)) if match else None


def _table_lines(table: Table) -> list[str]:
    lines: list[str] = []
    rows = list(table.rows)
    for index, row in enumerate(rows):
        cells = [
            cell.text.strip().replace("\n", " ") for cell in row.cells
        ]
        if not any(cells):
            continue
        lines.append("| " + " | ".join(cells) + " |")
        if index == 0 and len(rows) > 1:
            lines.append("| " + " | ".join("---" for _ in cells) + " |")
    return lines


def parse_docx(data: bytes, settings: Settings) -> str:
    try:
        document = Document(io.BytesIO(data))
    except Exception:
        fail("Word 文档无法解析（文件损坏或不是 .docx）", "parse_failed")

    parts: list[str] = []
    block_count = 0
    for block in _iter_blocks(document):
        block_count += 1
        if block_count > settings.kb_docx_max_blocks:
            fail(
                f"Word 内容块超过上限（{settings.kb_docx_max_blocks}），请拆分后再上传",
                "parse_failed",
            )
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if not text:
                continue
            level = _heading_level(block)
            parts.append(f"{'#' * level} {text}" if level else text)
        else:
            lines = _table_lines(block)
            if lines:
                parts.append("\n".join(lines))

    return ensure_text("\n\n".join(parts))
