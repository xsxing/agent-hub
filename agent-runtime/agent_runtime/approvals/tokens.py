"""审批等待期间的访问令牌加密。

超时 sweeper 需要在没有用户请求的情况下恢复图，因此把用户 access token 以
Fernet 加密后随 pending approval 保存；决策或超时恢复后立即清除。
密钥来自 ``AGENT_APPROVAL_TOKEN_KEY``，未设置时回退到 ``JWT_SECRET`` 派生。
"""

from __future__ import annotations

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken


def _secret() -> str | None:
    return os.environ.get("AGENT_APPROVAL_TOKEN_KEY") or os.environ.get("JWT_SECRET")


def _fernet() -> Fernet | None:
    secret = _secret()
    if not secret:
        return None
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
    return Fernet(key)


def encrypt_token(token: str | None) -> str | None:
    if not token:
        return None
    fernet = _fernet()
    if fernet is None:
        return None
    return fernet.encrypt(token.encode("utf-8")).decode("ascii")


def decrypt_token(value: str | None) -> str | None:
    if not value:
        return None
    fernet = _fernet()
    if fernet is None:
        return None
    try:
        return fernet.decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None
