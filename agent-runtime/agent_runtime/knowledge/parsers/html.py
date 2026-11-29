"""HTML 抽取：先用标准库清洗脚本/样式/嵌入对象，再转 Markdown。"""

from __future__ import annotations

import html
from html.parser import HTMLParser

import html2text

from ...framework.config import Settings
from .base import decode_text, ensure_text

_SKIP_TAGS = {"script", "style", "iframe", "object", "noscript", "template"}


class _Cleaner(HTMLParser):
    """保留普通标签，丢弃 script/style/iframe/object 等标签及其内容。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag: str, attrs):
        if tag in _SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        self.parts.append(self.get_starttag_text() or f"<{tag}>")

    def handle_startendtag(self, tag: str, attrs):
        if tag in _SKIP_TAGS or self.skip_depth:
            return
        self.parts.append(self.get_starttag_text() or f"<{tag}/>")

    def handle_endtag(self, tag: str):
        if tag in _SKIP_TAGS:
            if self.skip_depth:
                self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        self.parts.append(f"</{tag}>")

    def handle_data(self, data: str):
        if not self.skip_depth:
            self.parts.append(html.escape(data, quote=False))


def parse_html(data: bytes, settings: Settings) -> str:
    text = decode_text(data)
    cleaner = _Cleaner()
    cleaner.feed(text)
    cleaner.close()
    cleaned = "".join(cleaner.parts)
    converter = html2text.HTML2Text()
    converter.body_width = 0
    converter.ignore_links = True
    converter.ignore_images = True
    return ensure_text(converter.handle(cleaned))
