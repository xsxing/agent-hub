"""进程级运行时设置（JWT 密钥等），由应用工厂在启动时注入。"""

from __future__ import annotations

_jwt_secret: str | None = None


def configure_jwt_secret(secret: str) -> None:
    global _jwt_secret
    _jwt_secret = secret


def get_jwt_secret() -> str:
    if not _jwt_secret:
        raise RuntimeError("JWT_SECRET 尚未配置，应用未正确初始化")
    return _jwt_secret
