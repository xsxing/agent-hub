"""文档抽取的公共类型、扩展名白名单与基础校验。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import NoReturn

from ...framework.config import Settings
from ..service import KnowledgeError


@dataclass(frozen=True)
class ExtractedDocument:
    """解析后的文本与元数据；text 为 Markdown 风格。"""

    text: str
    content_type: str
    format: str


LEGACY_EXTENSIONS = frozenset({".doc", ".xls"})

IMAGE_EXTENSIONS = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".bmp",
        ".tif",
        ".tiff",
        ".svg",
        ".heic",
        ".avif",
        ".ico",
    }
)

TEXT_EXTENSIONS = frozenset(
    {
        ".txt",
        ".log",
        ".yaml",
        ".yml",
        ".xml",
        ".ini",
        ".conf",
        ".toml",
        ".py",
        ".js",
        ".ts",
        ".jsx",
        ".tsx",
        ".java",
        ".go",
        ".rs",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cs",
        ".php",
        ".rb",
        ".sh",
        ".sql",
        ".css",
        ".scss",
        ".vue",
    }
)

CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".html": "text/html",
    ".htm": "text/html",
    ".json": "application/json",
}

SUPPORTED_EXTENSIONS = frozenset(
    {
        ".pdf",
        ".docx",
        ".md",
        ".markdown",
        ".xlsx",
        ".csv",
        ".tsv",
        ".html",
        ".htm",
        ".json",
    }
    | TEXT_EXTENSIONS
)


def fail(message: str, code: str = "parse_failed") -> NoReturn:
    """抛出 400 业务错误；调用方无需再判断异常类型。"""
    raise KnowledgeError(message, 400, code)


def validate_file_type(filename: str) -> str:
    """校验扩展名并返回小写扩展名；拒绝旧版与非白名单格式。"""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in LEGACY_EXTENSIONS:
        fail(
            f"旧版 {ext} 不支持，请另存为 {'.docx' if ext == '.doc' else '.xlsx'} 后重试",
            "legacy_format",
        )
    if ext in IMAGE_EXTENSIONS:
        fail("不支持图片文件；请先 OCR 或转为文本", "unsupported_file_type")
    if ext not in SUPPORTED_EXTENSIONS:
        shown = ext or "无扩展名"
        fail(
            f"不支持的文件类型（{shown}）；支持 PDF/DOCX/Markdown/XLSX/CSV/TSV/HTML/JSON/纯文本",
            "unsupported_file_type",
        )
    return ext


def content_type_for(filename: str) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    return CONTENT_TYPES.get(ext, "text/plain")


def decode_text(data: bytes) -> str:
    """UTF-8 文本解码；二进制 / 空内容给出明确错误。"""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        fail("文档不是 UTF-8 文本，无法解析", "parse_failed")
    if "\x00" in text:
        fail("文档包含二进制内容，无法作为文本解析", "parse_failed")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        fail("文档没有可索引的文本", "no_text")
    return text


def ensure_text(text: str) -> str:
    text = (text or "").strip()
    if not text:
        fail("文档没有可索引的文本", "no_text")
    return text


def parser_settings(settings: Settings) -> Settings:
    """保留扩展点：解析器只依赖 Settings，不读取环境变量。"""
    return settings
