"""图片资产的签名 URL 令牌与图片类型嗅探。

令牌格式为 ``body.sig``：body 是 URL-safe base64 的 JSON（键排序、无空格），
sig 是 URL-safe base64 的 HMAC-SHA256。签名密钥可以是任意字符串；未显式配置
时用 :func:`derive_signing_key` 从 JWT_SECRET 派生，避免引入新密钥。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

_DERIVE_MESSAGE = b"agent-hub-asset-url-v1"


class AssetTokenError(ValueError):
    """资产令牌非法；``reason`` 区分格式错误、签名错误与过期。"""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    if not value:
        raise ValueError("empty base64url segment")
    padding = "=" * (-len(value) % 4)
    return base64.b64decode(value + padding, altchars=b"-_", validate=True)


def derive_signing_key(jwt_secret: str) -> str:
    """从 JWT_SECRET 派生资产签名密钥（HMAC-SHA256 十六进制）。"""
    return hmac.new(jwt_secret.encode("utf-8"), _DERIVE_MESSAGE, hashlib.sha256).hexdigest()


def _signature(body: str, key: str) -> bytes:
    return hmac.new(key.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()


def sign_asset_token(payload: dict[str, Any], key: str, ttl_seconds: int) -> str:
    """签发带过期时间（epoch 秒）的资产令牌，覆盖 payload 中的 ``exp``。"""
    claims = dict(payload)
    claims["exp"] = int(time.time()) + ttl_seconds
    raw = json.dumps(claims, sort_keys=True, separators=(",", ":"))
    body = _b64url_encode(raw.encode("utf-8"))
    sig = _b64url_encode(_signature(body, key))
    return f"{body}.{sig}"


def verify_asset_token(token: str, key: str) -> dict[str, Any]:
    """校验令牌并返回 payload；失败抛 :class:`AssetTokenError`。"""
    try:
        body, sig = token.split(".")
        body_bytes = _b64url_decode(body)
        sig_bytes = _b64url_decode(sig)
        payload = json.loads(body_bytes)
    except (ValueError, UnicodeDecodeError):
        raise AssetTokenError("malformed") from None
    if not isinstance(payload, dict):
        raise AssetTokenError("malformed")

    if not hmac.compare_digest(sig_bytes, _signature(body, key)):
        raise AssetTokenError("bad_signature")

    exp = payload.get("exp")
    if not isinstance(exp, int) or isinstance(exp, bool):
        raise AssetTokenError("malformed")
    if exp < int(time.time()):
        raise AssetTokenError("expired")
    return payload


_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_GIF_MAGICS = (b"GIF87a", b"GIF89a")


def sniff_image_mime(data: bytes) -> str | None:
    """按 magic bytes 识别图片类型；未知或非图片返回 None。"""
    if data[: len(_PNG_MAGIC)] == _PNG_MAGIC:
        return "image/png"
    if data[: len(_JPEG_MAGIC)] == _JPEG_MAGIC:
        return "image/jpeg"
    if data[:6] in _GIF_MAGICS:
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None
