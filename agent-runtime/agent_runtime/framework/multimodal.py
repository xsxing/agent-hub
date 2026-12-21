"""多模态消息内容构造：把可信图片资产转为 OpenAI 兼容的 image_url 内容块。

统一使用内联 ``data:<mime>;base64,...`` URL，避免向模型暴露任何本地路径或
内网可访问的图片地址；``detail`` 仅允许 ``auto`` / ``low`` / ``high``。
没有图片时调用方应保持纯字符串 ``content``，以兼容只接受文本的模型/供应商。
"""

from __future__ import annotations

import base64
from collections.abc import Iterable
from typing import Any

IMAGE_DETAILS = ("auto", "low", "high")
DEFAULT_IMAGE_DETAIL = "auto"


def normalize_detail(detail: Any) -> str:
    """返回合法 detail 值；缺省或非法值回退 ``auto``。"""
    return detail if isinstance(detail, str) and detail in IMAGE_DETAILS else DEFAULT_IMAGE_DETAIL


def data_url(mime: str, content: bytes) -> str:
    """把图片字节编码为 data URL。"""
    encoded = base64.b64encode(content).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def image_content_part(
    mime: str, content: bytes, detail: str = DEFAULT_IMAGE_DETAIL
) -> dict[str, Any]:
    """构造一个 OpenAI 多模态内容块。"""
    return {
        "type": "image_url",
        "image_url": {
            "url": data_url(mime, content),
            "detail": normalize_detail(detail),
        },
    }


def text_content_part(text: str) -> dict[str, Any]:
    """构造一个文本内容块。"""
    return {"type": "text", "text": text}


def build_user_content(text: str, image_parts: Iterable[dict[str, Any]]) -> str | list[Any]:
    """构造用户消息 ``content``：无图片保持字符串，有图片返回内容块数组。"""
    parts = list(image_parts)
    if not parts:
        return text
    content: list[dict[str, Any]] = []
    if text:
        content.append(text_content_part(text))
    content.extend(parts)
    return content


__all__ = [
    "DEFAULT_IMAGE_DETAIL",
    "IMAGE_DETAILS",
    "build_user_content",
    "data_url",
    "image_content_part",
    "normalize_detail",
    "text_content_part",
]
