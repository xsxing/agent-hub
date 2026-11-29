"""知识库多格式解析：各格式正例、结构信息、限制与错误码。"""

from __future__ import annotations

import io
from dataclasses import replace

import pytest
from docx import Document
from openpyxl import Workbook
from reportlab.lib import pdfencrypt
from reportlab.pdfgen import canvas

from agent_runtime.framework.config import Settings
from agent_runtime.knowledge.parsers import extract_document, validate_file_type
from agent_runtime.knowledge.service import KnowledgeError


def pdf_bytes(text: str = "退款政策 15 天", pages: int = 1, encrypt: bool = False) -> bytes:
    buffer = io.BytesIO()
    encryption = pdfencrypt.StandardEncryption("secret") if encrypt else None
    pdf = canvas.Canvas(buffer, encrypt=encryption)
    for _ in range(pages):
        if text:
            pdf.drawString(100, 750, text)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def docx_bytes(headings=("退款政策",), paragraphs=("15 天内可退",), table=None) -> bytes:
    document = Document()
    for heading in headings:
        document.add_heading(heading, level=1)
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    if table:
        rows, cols = len(table), len(table[0])
        grid = document.add_table(rows=rows, cols=cols)
        for r, row in enumerate(table):
            for c, value in enumerate(row):
                grid.cell(r, c).text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def xlsx_bytes(sheets: dict[str, list[list]]) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def assert_error(filename: str, data: bytes, code: str, settings=Settings()):
    with pytest.raises(KnowledgeError) as exc:
        extract_document(filename, data, settings)
    assert exc.value.code == code


def test_text_markdown_and_code():
    assert extract_document("note.txt", "纯文本内容".encode(), Settings()).text == "纯文本内容"
    assert "退款政策" in extract_document(
        "policy.md", "# 退款政策\n\n15 天".encode(), Settings()
    ).text
    code = extract_document("app.py", b"print('hi')", Settings())
    assert code.format == "text"
    assert "print" in code.text


def test_json_valid_and_invalid():
    parsed = extract_document(
        "policy.json", '{"policy":"退款 15 天"}'.encode(), Settings()
    )
    assert parsed.format == "json"
    assert "## JSON" in parsed.text
    assert "退款 15 天" in parsed.text
    assert_error("bad.json", b"{not json", "parse_failed")


def test_html_removes_scripts_and_styles():
    html = """
    <html><head><style>.x{color:red}</style></head>
    <body>
      <script>alert('evil')</script>
      <iframe src="x"></iframe>
      <h1>退款政策</h1><p>15 天可退</p>
    </body></html>
    """.encode("utf-8")
    parsed = extract_document("policy.html", html, Settings())
    assert parsed.format == "html"
    assert "退款政策" in parsed.text
    assert "15 天可退" in parsed.text
    assert "evil" not in parsed.text
    assert "color:red" not in parsed.text


def test_pdf_pages_and_errors():
    parsed = extract_document("policy.pdf", pdf_bytes("REFUND 15 DAYS", pages=2), Settings())
    assert parsed.format == "pdf"
    assert "第 1 页" in parsed.text
    assert "第 2 页" in parsed.text
    assert "REFUND 15 DAYS" in parsed.text

    assert_error("empty.pdf", pdf_bytes("", pages=1), "no_text")
    assert_error("bad.pdf", b"not a pdf", "parse_failed")
    assert_error("locked.pdf", pdf_bytes(encrypt=True), "parse_failed")
    assert_error(
        "long.pdf",
        pdf_bytes("退款", pages=2),
        "parse_failed",
        replace(Settings(), kb_pdf_max_pages=1),
    )


def test_docx_headings_tables_and_errors():
    parsed = extract_document(
        "policy.docx",
        docx_bytes(
            headings=("退款政策",),
            paragraphs=("15 天内可退",),
            table=[["条件", "天数"], ["商品完好", "15"]],
        ),
        Settings(),
    )
    assert parsed.format == "docx"
    assert "# 退款政策" in parsed.text
    assert "15 天内可退" in parsed.text
    assert "| 条件 | 天数 |" in parsed.text
    assert "| 商品完好 | 15 |" in parsed.text

    assert_error("empty.docx", docx_bytes(headings=(), paragraphs=()), "no_text")
    assert_error("bad.docx", b"not a docx", "parse_failed")
    assert_error(
        "many.docx",
        docx_bytes(headings=("一", "二"), paragraphs=("正文",)),
        "parse_failed",
        replace(Settings(), kb_docx_max_blocks=1),
    )


def test_xlsx_sheets_and_limits():
    parsed = extract_document(
        "policy.xlsx",
        xlsx_bytes(
            {
                "退款": [["条件", "天数"], ["商品完好", "15"]],
                "规则": [["说明", "值"], ["仅退款", "支持"]],
            }
        ),
        Settings(),
    )
    assert parsed.format == "xlsx"
    assert "## Sheet: 退款" in parsed.text
    assert "## Sheet: 规则" in parsed.text
    assert "| 商品完好 | 15 |" in parsed.text

    assert_error("empty.xlsx", xlsx_bytes({"空": []}), "no_text")
    assert_error("bad.xlsx", b"not an xlsx", "parse_failed")
    assert_error(
        "rows.xlsx",
        xlsx_bytes({"退款": [["a"], ["b"]]}),
        "parse_failed",
        replace(Settings(), kb_sheet_max_rows=1),
    )
    assert_error(
        "cols.xlsx",
        xlsx_bytes({"退款": [["a", "b"]]}),
        "parse_failed",
        replace(Settings(), kb_sheet_max_cols=1),
    )
    assert_error(
        "sheets.xlsx",
        xlsx_bytes({"一": [["a"]], "二": [["b"]]}),
        "parse_failed",
        replace(Settings(), kb_max_sheets=1),
    )


def test_csv_and_tsv():
    csv_text = "条件,天数\n商品完好,15\n".encode()
    parsed = extract_document("policy.csv", csv_text, Settings())
    assert parsed.format == "csv"
    assert "## CSV" in parsed.text
    assert "| 商品完好 | 15 |" in parsed.text

    tsv_text = "条件\t天数\n商品完好\t15\n".encode()
    parsed = extract_document("policy.tsv", tsv_text, Settings())
    assert parsed.format == "tsv"
    assert "## TSV" in parsed.text

    assert_error("empty.csv", b"", "no_text")
    assert_error(
        "cols.csv", b"a,b\n", "parse_failed", replace(Settings(), kb_sheet_max_cols=1)
    )


def test_unsupported_and_legacy_extensions():
    for name in ("a.jpg", "a.png", "a.zip", "a.mp3", "a.exe", "a.unknown"):
        with pytest.raises(KnowledgeError) as exc:
            validate_file_type(name)
        assert exc.value.code == "unsupported_file_type"
    for name in ("a.doc", "a.xls"):
        with pytest.raises(KnowledgeError) as exc:
            validate_file_type(name)
        assert exc.value.code == "legacy_format"


def test_binary_text_and_empty():
    assert_error("bad.txt", b"\xff\xfe\x00", "parse_failed")
    assert_error("nul.txt", b"hello\x00world", "parse_failed")
    assert_error("empty.txt", b"   \n\n", "no_text")


def test_content_type_mapping():
    docx_type = (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    xlsx_type = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    cases = [
        ("a.pdf", pdf_bytes("REFUND"), "application/pdf"),
        ("a.docx", docx_bytes(paragraphs=("正文",)), docx_type),
        ("a.md", b"# title", "text/markdown"),
        ("a.xlsx", xlsx_bytes({"S": [["a"]]}), xlsx_type),
        ("a.csv", b"a,b\n", "text/csv"),
        ("a.tsv", b"a\tb\n", "text/tab-separated-values"),
        ("a.html", b"<h1>x</h1>", "text/html"),
        ("a.json", b'{"a": 1}', "application/json"),
        ("a.txt", b"x", "text/plain"),
    ]
    for filename, data, expected in cases:
        assert extract_document(filename, data, Settings()).content_type == expected
