"""会话展示文本辅助：标题回退、控制字符清理、查询片段与脱敏。

搜索、导出与公开分享共用同一套纯文本处理规则，避免各处行为漂移：

- 标题回退与工作区会话列表保持一致（首条用户消息压缩空白后截断 80 字符）；
- 控制字符 / 双向覆盖 / 零宽字符一律清理；
- 常见令牌、API Key、密码、认证头复用 ``redact_secrets`` 脱敏；
- 片段只生成普通文本（JSON 字符串），不做 HTML 拼接。
"""

from __future__ import annotations

import re

from .context.summary import redact_secrets
from .prompt_security.sanitize import strip_dangerous_controls

SESSION_TITLE_LENGTH = 80
SNIPPET_RADIUS = 60
MAX_SNIPPET_LENGTH = 280


def fallback_session_title(content: str | None) -> str:
    """会话标题回退：首条 user 消息压缩空白后截断，无内容时为“新会话”。"""
    if not content:
        return "新会话"
    text = " ".join(strip_dangerous_controls(str(content)).split())
    if not text:
        return "新会话"
    return text[:SESSION_TITLE_LENGTH]


def sanitize_plain_text(
    text: str | None,
    *,
    max_chars: int | None = None,
    redact: bool = True,
) -> str:
    """清理危险控制字符并按需脱敏、截断；保持正文原有换行与空白。"""
    if not text:
        return ""
    cleaned = strip_dangerous_controls(str(text))
    if redact:
        cleaned = redact_secrets(cleaned)
    if max_chars is not None and max_chars >= 0 and len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars]
    return cleaned


def make_snippet(content: str | None, query: str, *, radius: int = SNIPPET_RADIUS) -> str:
    """围绕首个不区分大小写的查询命中截取上下文片段（纯文本 + 省略号）。"""
    if not content:
        return ""
    text = " ".join(strip_dangerous_controls(str(content)).split())
    if not text:
        return ""
    if query:
        match = re.search(re.escape(query), text, re.IGNORECASE)
        if match is None:
            return redact_secrets(text[:MAX_SNIPPET_LENGTH])
        start = max(0, match.start() - radius)
        end = min(len(text), match.end() + radius)
        snippet = text[start:end]
        if len(snippet) > MAX_SNIPPET_LENGTH:
            snippet = snippet[:MAX_SNIPPET_LENGTH]
        if start > 0:
            snippet = "…" + snippet
        if end < len(text):
            snippet = snippet + "…"
        return redact_secrets(snippet)
    return redact_secrets(text[:MAX_SNIPPET_LENGTH])
