"""后台自动化资源凭证：向 Hub Server 申请专属 refresh token 并在过期时刷新。

每个定时任务 / Webhook / 批量运行持有自己的 refresh token，避免与浏览器登录态
或其他资源共享一次性轮换 token 而互相作废。
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 10.0


class BackgroundTokenError(Exception):
    """后台凭证申请/刷新失败。

    kind:
      - ``auth``          Hub Server 拒绝令牌（401/400 等），需重新登录
      - ``unavailable``   网络/5xx/响应异常等鉴权服务不可用
    """

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


async def _post_json(
    url: str,
    payload: dict[str, Any] | None,
    *,
    access_token: str | None = None,
    client: httpx.AsyncClient | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    headers: dict[str, str] = {}
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    owns_client = client is None
    http = client or httpx.AsyncClient()
    try:
        response = await http.post(
            url,
            json=payload if payload is not None else {},
            headers=headers,
            timeout=timeout,
        )
    except httpx.HTTPError as exc:
        raise BackgroundTokenError(
            "unavailable", f"登录服务不可达: {exc.__class__.__name__}"
        ) from None
    finally:
        if owns_client:
            await http.aclose()

    if response.status_code in (400, 401, 403):
        raise BackgroundTokenError("auth", "后台凭证无效或已过期")
    if response.status_code < 200 or response.status_code >= 300:
        raise BackgroundTokenError("unavailable", f"登录服务返回 HTTP {response.status_code}")
    try:
        body = response.json()
    except ValueError:
        raise BackgroundTokenError("unavailable", "登录服务响应不是合法 JSON") from None
    if not isinstance(body, dict):
        raise BackgroundTokenError("unavailable", "登录服务响应格式异常")
    return body


async def fetch_background_refresh_token(
    hub_server_url: str,
    access_token: str,
    *,
    client: httpx.AsyncClient | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """用当前 access token 向 Hub Server 申请独立的后台 refresh token。"""
    url = f"{hub_server_url.rstrip('/')}/api/auth/background-token"
    body = await _post_json(url, None, access_token=access_token, client=client, timeout=timeout)
    refresh = body.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        raise BackgroundTokenError("unavailable", "登录服务未返回 refresh_token")
    return refresh


async def refresh_token_pair(
    hub_server_url: str,
    refresh_token: str,
    *,
    client: httpx.AsyncClient | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[str, str]:
    """用 refresh token 换取新的 (access_token, refresh_token) 对。"""
    url = f"{hub_server_url.rstrip('/')}/api/auth/refresh"
    body = await _post_json(
        url,
        {"refresh_token": refresh_token},
        client=client,
        timeout=timeout,
    )
    access = body.get("access_token")
    refresh = body.get("refresh_token")
    if not isinstance(access, str) or not access:
        raise BackgroundTokenError("unavailable", "登录服务未返回 access_token")
    if not isinstance(refresh, str) or not refresh:
        raise BackgroundTokenError("unavailable", "登录服务未返回 refresh_token")
    return access, refresh


__all__ = [
    "BackgroundTokenError",
    "DEFAULT_TIMEOUT_SECONDS",
    "fetch_background_refresh_token",
    "refresh_token_pair",
]
