"""聊天图片附件：把请求中的资产引用解析为可信、可发给模型的图片。

安全边界：

- 只接受 ``asset_id`` 或后端签发的 ``asset_token``（二选一），不接受任意外部 URL；
- 资产必须属于当前用户；签名令牌必须验签、未过期且 ``uid`` 与当前用户一致；
- 类型按 magic bytes 识别，仅支持 PNG / JPEG / GIF / WebP；大小受
  ``image_max_bytes`` 与单消息数量上限约束；
- 发给模型时使用 base64 data URL，不暴露工作区/资产存储路径。

列表接口只返回元数据（``asset_id`` / ``mime`` / ``size`` / ``detail``），
不把图片内容或 base64 落库；历史渲染由前端按 asset id 重新签名获取。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ..framework.config import Settings
from ..framework.multimodal import image_content_part, normalize_detail
from .service import ASSET_MAX_FILE_BYTES, get_asset
from .signing import AssetTokenError, sniff_image_mime, verify_asset_token

# 与公开读取端点保持一致的单令牌长度上限，避免解析超大输入。
MAX_ASSET_TOKEN_LENGTH = 4096


class ImageAttachmentError(ValueError):
    """图片附件校验失败；``code`` 供接口层映射错误响应。"""

    def __init__(self, message: str, code: str = "invalid_image_attachment") -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class ResolvedImage:
    """已通过校验的图片附件（含原始字节，仅用于本轮模型输入）。"""

    asset_id: str
    mime: str
    size: int
    detail: str
    content: bytes

    def metadata(self) -> dict[str, Any]:
        """可持久化/返回给前端的附件元数据（不含图片内容）。"""
        return {
            "asset_id": self.asset_id,
            "mime": self.mime,
            "size": self.size,
            "detail": self.detail,
        }

    def content_part(self) -> dict[str, Any]:
        """转为 OpenAI image_url 内容块。"""
        return image_content_part(self.mime, self.content, self.detail)


def _attachment_fields(item: Any) -> tuple[str | None, str | None, str]:
    """从 dict / 对象中读取 (asset_id, asset_token, detail)。

    兼容三种可信引用写法：
    - ``asset_id``：资产 uuid；
    - ``asset_token``：``/api/assets/sign`` 返回的 token（也允许完整
      ``/api/assets/<token>`` URL 或 ``asset://<id>``）；
    - ``url``：仅限后端签发的 ``/api/assets/<token>`` URL 或 ``asset://<id>``。
    其他 URL 形状会作为无效 token 被拒绝，不会发起任何外网请求。
    """
    if isinstance(item, dict):
        asset_id = item.get("asset_id")
        token = item.get("asset_token")
        url = item.get("url")
        detail = item.get("detail")
    else:
        asset_id = getattr(item, "asset_id", None)
        token = getattr(item, "asset_token", None)
        url = getattr(item, "url", None)
        detail = getattr(item, "detail", None)
    asset_id = asset_id.strip() if isinstance(asset_id, str) and asset_id.strip() else None
    raw = token if isinstance(token, str) and token.strip() else url
    token = raw.strip() if isinstance(raw, str) and raw.strip() else None
    if token is not None:
        if token.startswith("asset://"):
            if asset_id is None:
                asset_id = token[len("asset://") :].strip() or None
            token = None
        elif token.startswith("/api/assets/"):
            token = token[len("/api/assets/") :].strip() or None
    return asset_id, token, normalize_detail(detail)


def _asset_id_from_token(token: str, *, user_id: int, settings: Settings) -> str:
    if len(token) > MAX_ASSET_TOKEN_LENGTH:
        raise ImageAttachmentError("图片资产令牌无效或已过期", "invalid_asset_token")
    try:
        payload = verify_asset_token(token, settings.asset_signing_key)
    except AssetTokenError, ValueError, RecursionError:
        raise ImageAttachmentError("图片资产令牌无效或已过期", "invalid_asset_token") from None
    if payload.get("v") != 1 or payload.get("kind") != "asset" or payload.get("uid") != user_id:
        raise ImageAttachmentError("图片资产令牌无效或已过期", "invalid_asset_token")
    asset_id = payload.get("aid")
    if not isinstance(asset_id, str) or not asset_id:
        raise ImageAttachmentError("图片资产令牌无效或已过期", "invalid_asset_token")
    return asset_id


async def _load_resolved(
    session: AsyncSession,
    *,
    asset_id: str,
    user_id: int,
    detail: str,
    settings: Settings,
) -> ResolvedImage:
    asset = await get_asset(session, asset_id, user_id=user_id)
    if asset is None:
        raise ImageAttachmentError("图片资产不存在", "asset_not_found")
    content = bytes(asset.content or b"")
    size = len(content)
    mime = sniff_image_mime(content[:16])
    if mime is None or not str(asset.mime or "").startswith("image/"):
        raise ImageAttachmentError("不支持的图片类型", "unsupported_image")
    if size == 0:
        raise ImageAttachmentError("图片资产内容为空", "invalid_image_attachment")
    limit = min(int(settings.image_max_bytes), ASSET_MAX_FILE_BYTES)
    if size > limit:
        raise ImageAttachmentError("图片超过大小上限", "image_too_large")
    return ResolvedImage(
        asset_id=asset.id,
        mime=str(asset.mime or mime),
        size=size,
        detail=normalize_detail(detail),
        content=content,
    )


async def resolve_image_attachments(
    session: AsyncSession,
    *,
    user_id: int,
    attachments: list[Any],
    settings: Settings,
) -> list[ResolvedImage]:
    """校验并解析聊天请求中的图片附件；非法时抛 :class:`ImageAttachmentError`。"""
    if not attachments:
        return []
    if len(attachments) > settings.chat_image_max_count:
        raise ImageAttachmentError(
            f"单条消息最多携带 {settings.chat_image_max_count} 张图片",
            "too_many_images",
        )
    resolved: list[ResolvedImage] = []
    for item in attachments:
        asset_id, token, detail = _attachment_fields(item)
        if bool(asset_id) == bool(token):
            raise ImageAttachmentError(
                "每张图片必须且只能提供 asset_id 或 asset_token", "invalid_image_attachment"
            )
        if token:
            asset_id = _asset_id_from_token(token, user_id=user_id, settings=settings)
        assert asset_id is not None
        resolved.append(
            await _load_resolved(
                session,
                asset_id=asset_id,
                user_id=user_id,
                detail=detail,
                settings=settings,
            )
        )
    return resolved


async def resolve_stored_images(
    session: AsyncSession,
    *,
    user_id: int,
    metadata: list[Any],
    settings: Settings,
) -> list[ResolvedImage]:
    """解析历史消息中已持久化的附件元数据；资产已删除或失效时静默跳过。"""
    if not metadata:
        return []
    resolved: list[ResolvedImage] = []
    for item in metadata[: settings.chat_image_max_count]:
        asset_id, _token, detail = _attachment_fields(item)
        if not asset_id:
            continue
        try:
            image = await _load_resolved(
                session,
                asset_id=asset_id,
                user_id=user_id,
                detail=detail,
                settings=settings,
            )
        except ImageAttachmentError:
            continue
        resolved.append(image)
    return resolved


__all__ = [
    "ImageAttachmentError",
    "ResolvedImage",
    "resolve_image_attachments",
    "resolve_stored_images",
]
