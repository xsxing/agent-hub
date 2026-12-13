"""不可信内容的确定性清理与边界转义。

只做安全相关的最小变换：移除控制/双向/零宽字符，转义数据块边界标签。
不做 NFKC 归一化，避免改变代码、公式或多语言正文。
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# C0/C1 控制字符；保留 \n(\x0a)、\r(\x0d)、\t(\x09)。
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# 双向覆盖/隔离字符；可被用来伪造文本顺序或隐藏指令。
_BIDI_RE = re.compile(r"[\u202a-\u202e\u2066-\u2069]")
# 零宽字符与 BOM；可被用来拆分关键词或隐藏内容。
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u2060-\u2064\ufeff]")

# 所有可能用于伪造来源或提前闭合的数据块标签。
_BOUNDARY_TAGS: tuple[str, ...] = (
    "untrusted_data",
    "referenced_files",
    "referenced_sessions",
    "file",
    "session",
    "skill",
    "user_memory",
    "history_summary",
)


def strip_dangerous_controls(text: str) -> str:
    """移除控制字符、双向覆盖与零宽字符；保留换行、回车与制表。"""
    if not text:
        return ""
    cleaned = _CONTROL_RE.sub("", text)
    cleaned = _BIDI_RE.sub("", cleaned)
    return _ZERO_WIDTH_RE.sub("", cleaned)


def escape_boundary_tags(text: str, *, tags: Iterable[str] | None = None) -> str:
    """把数据块相关的开始/结束标签转义为文本，防止内容提前闭合数据块。

    大小写不敏感，并允许标签名前后出现空白；只处理真正的标签边界，
    不误伤普通的小于号与正文。
    """
    if not text:
        return ""
    names = tuple(_BOUNDARY_TAGS if tags is None else tags)
    if not names:
        return text
    pattern = re.compile(
        r"<\s*/?\s*(?:" + "|".join(re.escape(name) for name in names) + r")(?=[\s>/])[^>]*>",
        re.IGNORECASE,
    )
    return pattern.sub(lambda match: f"&lt;{match.group(0)[1:-1]}&gt;", text)


def truncate(text: str, max_chars: int | None) -> tuple[str, bool]:
    """按字符数截断并追加固定标记；``max_chars`` 为空或 <=0 表示不截断。"""
    if not text or max_chars is None or max_chars <= 0 or len(text) <= max_chars:
        return text, False
    return text[:max_chars].rstrip() + "\n\n[内容已截断]", True
