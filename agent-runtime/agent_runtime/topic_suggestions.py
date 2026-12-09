"""AI 话题推荐：按最新一轮对话生成可点击的后续追问。

与 ``session_titles.py`` 相同的增强信息模式：用当前会话模型额外做一次
轻量调用；任何失败（解析失败、超时、调用异常）都只记录日志并返回空
列表，绝不影响主回复或运行状态。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import replace
from typing import Any

from .framework.config import Settings
from .framework.llm import LLMConfig

logger = logging.getLogger(__name__)

# 构造提示词时用户消息/助手回复各自的最大字符数，避免把整段历史塞进推荐调用。
PROMPT_TEXT_LIMIT = 2000
MAX_LABEL_CHARS = 40
MAX_MESSAGE_CHARS = 500

SUGGESTIONS_SYSTEM_PROMPT = (
    "你是一个对话话题推荐生成器。根据最新一轮用户消息与助手回复，"
    "生成 2–3 个用户可能想继续追问的中文问题或话题。要求："
    "每个推荐包含简短按钮文案 label（不超过 10 个汉字）和可直接发送的完整问题 message；"
    "必须围绕本轮主题，不要重复用户已经问过的问题，不要编造与对话无关的话题；"
    '只输出 JSON 数组，元素形如 {"label": "...", "message": "..."}，'
    "不要输出解释或 Markdown 代码块。"
)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _clip(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(str(text).split())[:PROMPT_TEXT_LIMIT]


def _clean(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text[:limit].strip()


def build_suggestions_prompt(
    user_message: str | None, assistant_reply: str | None
) -> list[dict[str, str]]:
    """构造话题推荐提示词（OpenAI 风格消息列表）。"""
    user_text = _clip(user_message) or "（空）"
    reply_text = _clip(assistant_reply) or "（空）"
    return [
        {"role": "system", "content": SUGGESTIONS_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"用户消息：\n{user_text}\n\n助手回复：\n{reply_text}\n\n请生成话题推荐 JSON 数组。"
            ),
        },
    ]


def _try_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError, TypeError:
        return None


def _extract_payload(raw: str | None) -> Any:
    """从模型输出中提取 JSON：直接解析、代码块，或首个数组/对象片段。"""
    text = str(raw or "").strip()
    if not text:
        return None

    fenced = _FENCE_RE.search(text)
    if fenced:
        text = fenced.group(1).strip()

    payload = _try_json(text)
    if payload is not None:
        return payload

    for start_char, end_char in (("[", "]"), ("{", "}")):
        start = text.find(start_char)
        end = text.rfind(end_char)
        if start != -1 and end > start:
            payload = _try_json(text[start : end + 1])
            if payload is not None:
                return payload
    return None


def parse_suggestions(raw: str | None, max_items: int) -> list[dict]:
    """解析模型输出为 ``[{action, label, message}]``；任何异常都回退空列表。"""
    try:
        limit = int(max_items)
    except TypeError, ValueError:
        return []
    if limit <= 0:
        return []

    payload = _extract_payload(raw)
    if isinstance(payload, list):
        items: list[Any] = payload
    elif isinstance(payload, dict):
        items = []
        for key in ("suggestions", "items", "actions"):
            value = payload.get(key)
            if isinstance(value, list):
                items = value
                break
    else:
        return []

    actions: list[dict] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        label = _clean(item.get("label"), MAX_LABEL_CHARS)
        message = _clean(item.get("message"), MAX_MESSAGE_CHARS)
        if not label or not message or message in seen:
            continue
        seen.add(message)
        actions.append(
            {
                "action": f"topic_{len(actions) + 1}",
                "label": label,
                "message": message,
            }
        )
        if len(actions) >= limit:
            break
    return actions


async def generate_topic_suggestions(
    *,
    gateway: Any,
    config: LLMConfig,
    user_message: str | None,
    assistant_reply: str | None,
    settings: Settings,
) -> list[dict]:
    """用当前会话模型生成话题推荐；失败或关闭时返回空列表，从不抛异常。"""
    if not settings.topic_suggestions_enabled:
        return []
    if not (assistant_reply or "").strip():
        return []
    try:
        prompt = build_suggestions_prompt(user_message, assistant_reply)
        suggestion_config = replace(config, temperature=0.4, reasoning_effort=None)
        response = await asyncio.wait_for(
            gateway.chat(prompt, None, suggestion_config),
            timeout=float(settings.topic_suggestions_timeout),
        )
        return parse_suggestions(getattr(response, "content", ""), settings.topic_suggestions_max)
    except Exception as exc:  # noqa: BLE001 - 推荐是增强信息，失败不能影响主流程
        logger.warning("生成话题推荐失败 (%s)", type(exc).__name__)
        return []


__all__ = [
    "build_suggestions_prompt",
    "generate_topic_suggestions",
    "parse_suggestions",
]
