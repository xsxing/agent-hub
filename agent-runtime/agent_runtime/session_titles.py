"""AI 会话标题生成（design D2/D3/D7）。

首轮成功运行后，用当前生效模型根据首条用户消息与助手回复生成短标题：

- 使用 ``gateway.chat(prompt, None, title_config)``，温度 0.2、不携带思考等级；
- 用 ``asyncio.wait_for`` 施加 ``AGENT_SESSION_TITLE_TIMEOUT``；
- 清洗空白、成对引号/反引号、Markdown 标记与“标题：”前缀，并按
  ``AGENT_SESSION_TITLE_MAX_CHARS`` 截断；
- 落库使用 ``UPDATE ... WHERE session_id = :sid AND title IS NULL``，
  保证手动标题或并发生成的标题不会被覆盖；
- 任何失败（调用异常、超时、空结果）都只记录日志并返回 ``None``，绝不影响
  主对话响应。
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import replace
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from .framework.config import Settings
from .framework.llm import LLMConfig
from .models import ChatSession

logger = logging.getLogger(__name__)

# 构造提示词时用户消息/助手回复各自的最大字符数，避免把整段历史塞进标题调用。
PROMPT_TEXT_LIMIT = 2000

_QUOTES = "\"'`“”‘’「」『』"
_PREFIX_RE = re.compile(r"^(?:会话)?(?:标题|title)\s*[:：]\s*", re.IGNORECASE)
_LEADING_MARKDOWN_RE = re.compile(r"^[#>*_`\-\s]+")
_TRAILING_MARKDOWN_RE = re.compile(r"[#>*_`\s]+$")
_INLINE_MARKDOWN = ("**", "__", "`")

TITLE_SYSTEM_PROMPT = (
    "你是一个会话标题生成器。根据用户消息与助手回复生成一个简短、具体、可读的"
    "会话标题。要求：使用对话的主要语言；只输出标题本身，不要解释；"
    "不要包含引号、反引号、Markdown 标记、前缀或换行；"
    "长度不超过 {max_chars} 个字符。"
)


def _clip(text: str | None) -> str:
    if not text:
        return ""
    normalized = " ".join(str(text).split())
    return normalized[:PROMPT_TEXT_LIMIT]


def build_title_prompt(
    user_message: str | None, assistant_reply: str | None, max_chars: int
) -> list[dict[str, str]]:
    """构造标题生成提示词（OpenAI 风格消息列表）。"""
    user_text = _clip(user_message) or "（空）"
    reply_text = _clip(assistant_reply) or "（空）"
    return [
        {
            "role": "system",
            "content": TITLE_SYSTEM_PROMPT.format(max_chars=max_chars),
        },
        {
            "role": "user",
            "content": (f"用户消息：\n{user_text}\n\n助手回复：\n{reply_text}\n\n请生成会话标题。"),
        },
    ]


def sanitize_title(raw: str | None, max_chars: int) -> str:
    """清洗模型输出：空白归一化、去前缀/引号/Markdown，并截断到上限。"""
    if not raw:
        return ""
    text = " ".join(str(raw).split())
    # 先去掉 Markdown 前缀，再识别“标题：”前缀，兼容 **标题：xxx** 这类输出。
    text = _LEADING_MARKDOWN_RE.sub("", text).strip()
    text = _PREFIX_RE.sub("", text).strip()
    # 成对包裹的引号/反引号（可能多层）。
    while len(text) >= 2 and text[0] == text[-1] and text[0] in _QUOTES:
        text = text[1:-1].strip()
    for marker in _INLINE_MARKDOWN:
        text = text.replace(marker, "")
    text = text.strip().strip(_QUOTES).strip()
    text = _LEADING_MARKDOWN_RE.sub("", text)
    text = _TRAILING_MARKDOWN_RE.sub("", text).strip()
    limit = max(1, int(max_chars))
    if len(text) > limit:
        text = text[:limit].strip()
    return text


async def generate_session_title(
    *,
    session: AsyncSession,
    session_id: str,
    user_message: str | None,
    assistant_reply: str | None,
    gateway: Any,
    config: LLMConfig,
    settings: Settings,
) -> str | None:
    """尝试生成并条件写入会话标题；失败返回 ``None``，从不向调用方抛异常。"""
    if not settings.session_title_enabled:
        return None
    try:
        prompt = build_title_prompt(user_message, assistant_reply, settings.session_title_max_chars)
        title_config = replace(config, temperature=0.2, reasoning_effort=None)
        response = await asyncio.wait_for(
            gateway.chat(prompt, None, title_config),
            timeout=float(settings.session_title_timeout),
        )
        title = sanitize_title(getattr(response, "content", ""), settings.session_title_max_chars)
        if not title:
            logger.warning("会话标题为空，保留回退标题 session_id=%s", session_id)
            return None
        await session.execute(
            update(ChatSession)
            .where(ChatSession.session_id == session_id, ChatSession.title.is_(None))
            .values(title=title)
        )
        await session.commit()
        return title
    except Exception as exc:  # noqa: BLE001 - 标题是增强信息，失败不能影响主流程
        logger.warning("生成会话标题失败 session_id=%s (%s)", session_id, type(exc).__name__)
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001 - 回滚失败也保持原错误
            pass
        return None


__all__ = ["build_title_prompt", "generate_session_title", "sanitize_title"]
