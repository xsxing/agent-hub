"""Markdown / 纯文本 / JSON 抽取。"""

from __future__ import annotations

import json

from ...framework.config import Settings
from .base import decode_text, fail


def parse_markdown(data: bytes, settings: Settings) -> str:
    return decode_text(data)


def parse_text(data: bytes, settings: Settings) -> str:
    return decode_text(data)


def parse_json(data: bytes, settings: Settings) -> str:
    text = decode_text(data)
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        fail("JSON 格式不合法，无法解析", "parse_failed")
    return "## JSON\n\n" + json.dumps(value, ensure_ascii=False, indent=2)
