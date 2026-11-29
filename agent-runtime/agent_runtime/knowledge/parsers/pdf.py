"""PDF 文本层抽取：按页保留结构，不做 OCR。"""

from __future__ import annotations

import io

from pypdf import PdfReader

from ...framework.config import Settings
from .base import fail


def parse_pdf(data: bytes, settings: Settings) -> str:
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception:
        fail("PDF 无法解析（文件损坏或不是合法 PDF）", "parse_failed")

    if reader.is_encrypted:
        fail("PDF 已加密，请先解密后再上传", "parse_failed")

    try:
        page_count = len(reader.pages)
    except Exception:
        fail("PDF 页数读取失败", "parse_failed")
    if page_count > settings.kb_pdf_max_pages:
        fail(
            f"PDF 页数超过上限（{settings.kb_pdf_max_pages}），请拆分后再上传",
            "parse_failed",
        )

    parts: list[str] = []
    for index, page in enumerate(reader.pages, start=1):
        try:
            text = (page.extract_text() or "").strip()
        except Exception:
            fail(f"PDF 第 {index} 页文本抽取失败", "parse_failed")
        if text:
            parts.append(f"## 第 {index} 页\n\n{text}")

    if not parts:
        fail("PDF 没有可提取文本，可能是扫描版；请先 OCR 或转为文本", "no_text")
    return "\n\n".join(parts)
