"""知识库文档抽取入口：扩展名白名单、解析器注册与统一错误映射。"""

from __future__ import annotations

import logging

from ...framework.config import Settings
from ..service import KnowledgeError
from .base import (
    CONTENT_TYPES,
    IMAGE_EXTENSIONS,
    LEGACY_EXTENSIONS,
    SUPPORTED_EXTENSIONS,
    TEXT_EXTENSIONS,
    ExtractedDocument,
    content_type_for,
    ensure_text,
    fail,
    validate_file_type,
)
from .docx import parse_docx
from .html import parse_html
from .pdf import parse_pdf
from .spreadsheet import parse_csv, parse_tsv, parse_xlsx
from .text import parse_json, parse_markdown, parse_text

logger = logging.getLogger(__name__)

_FORMATS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".md": "markdown",
    ".markdown": "markdown",
    ".xlsx": "xlsx",
    ".csv": "csv",
    ".tsv": "tsv",
    ".html": "html",
    ".htm": "html",
    ".json": "json",
}
for _ext in TEXT_EXTENSIONS:
    _FORMATS.setdefault(_ext, "text")

_PARSERS = {
    ".pdf": parse_pdf,
    ".docx": parse_docx,
    ".md": parse_markdown,
    ".markdown": parse_markdown,
    ".xlsx": parse_xlsx,
    ".csv": parse_csv,
    ".tsv": parse_tsv,
    ".html": parse_html,
    ".htm": parse_html,
    ".json": parse_json,
}
for _ext in TEXT_EXTENSIONS:
    _PARSERS.setdefault(_ext, parse_text)


def extract_document(
    filename: str, data: bytes, settings: Settings
) -> ExtractedDocument:
    """按扩展名抽取文本；业务错误保留具体 code，未知异常统一为 parse_failed。"""
    ext = validate_file_type(filename)
    parser = _PARSERS.get(ext)
    if parser is None:
        fail(f"不支持的文件类型（{ext}）", "unsupported_file_type")
    try:
        text = parser(data, settings)
    except KnowledgeError:
        raise
    except Exception as exc:  # noqa: BLE001 - 解析库异常不应变成 500
        logger.warning("文档解析失败 [%s]: %s", ext, exc.__class__.__name__)
        fail("文件解析失败（格式损坏或不受支持）", "parse_failed")
    return ExtractedDocument(
        text=ensure_text(text),
        content_type=content_type_for(filename),
        format=_FORMATS.get(ext, "text"),
    )


__all__ = [
    "CONTENT_TYPES",
    "IMAGE_EXTENSIONS",
    "LEGACY_EXTENSIONS",
    "SUPPORTED_EXTENSIONS",
    "TEXT_EXTENSIONS",
    "ExtractedDocument",
    "extract_document",
    "validate_file_type",
]
