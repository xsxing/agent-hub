"""XLSX / CSV / TSV 抽取：按 sheet 或行转成可读文本。"""

from __future__ import annotations

import csv
import io

from openpyxl import load_workbook

from ...framework.config import Settings
from .base import decode_text, fail


def _cell_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip().replace("\n", " ")


def parse_xlsx(data: bytes, settings: Settings) -> str:
    try:
        workbook = load_workbook(
            io.BytesIO(data), read_only=True, data_only=True
        )
    except Exception:
        fail("Excel 文档无法解析（文件损坏或不是 .xlsx）", "parse_failed")

    try:
        sheets = list(workbook.worksheets)
        if len(sheets) > settings.kb_max_sheets:
            fail(
                f"Excel sheet 数超过上限（{settings.kb_max_sheets}）",
                "parse_failed",
            )
        parts: list[str] = []
        for sheet in sheets:
            rows: list[str] = []
            for row in sheet.iter_rows(values_only=True):
                if len(row) > settings.kb_sheet_max_cols:
                    fail(
                        f"Excel 列数超过上限（{settings.kb_sheet_max_cols}）",
                        "parse_failed",
                    )
                cells = [_cell_text(value) for value in row]
                if not any(cells):
                    continue
                rows.append("| " + " | ".join(cells) + " |")
                if len(rows) > settings.kb_sheet_max_rows:
                    fail(
                        f"Excel 行数超过上限（{settings.kb_sheet_max_rows}）",
                        "parse_failed",
                    )
            if rows:
                parts.append(f"## Sheet: {sheet.title}\n\n" + "\n".join(rows))
    finally:
        workbook.close()

    if not parts:
        fail("Excel 没有可索引的文本", "no_text")
    return "\n\n".join(parts)


def _parse_delimited(data: bytes, settings: Settings, delimiter: str, label: str) -> str:
    text = decode_text(data)
    rows: list[str] = []
    try:
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        for row in reader:
            if len(row) > settings.kb_sheet_max_cols:
                fail(
                    f"{label} 列数超过上限（{settings.kb_sheet_max_cols}）",
                    "parse_failed",
                )
            cells = [cell.strip().replace("\n", " ") for cell in row]
            if not any(cells):
                continue
            rows.append("| " + " | ".join(cells) + " |")
            if len(rows) > settings.kb_sheet_max_rows:
                fail(
                    f"{label} 行数超过上限（{settings.kb_sheet_max_rows}）",
                    "parse_failed",
                )
    except csv.Error:
        fail(f"{label} 格式不合法，无法解析", "parse_failed")
    if not rows:
        fail(f"{label} 没有可索引的文本", "no_text")
    return f"## {label}\n\n" + "\n".join(rows)


def parse_csv(data: bytes, settings: Settings) -> str:
    return _parse_delimited(data, settings, ",", "CSV")


def parse_tsv(data: bytes, settings: Settings) -> str:
    return _parse_delimited(data, settings, "\t", "TSV")
