"""DeepSeek Search / Fetch provider。

独立接口与对话模型无关：只要持有 DeepSeek API Key，GLM/custom 对话也可以使用。
"""

from __future__ import annotations

from typing import Any

import httpx

from ..mcp_tools import http_client_scope
from .base import (
    FetchResult,
    ProviderError,
    SearchResult,
    http_error,
    optional_float,
    optional_int,
    optional_str,
)


class DeepSeekProvider:
    """DeepSeek 官方 Search/Fetch API 的异步客户端。"""

    name = "deepseek"
    label = "DeepSeek"

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.deepseek.com",
        timeout: float = 15.0,
        client: httpx.AsyncClient | None = None,
    ):
        self._api_key = api_key
        self._base_url = (base_url or "https://api.deepseek.com").rstrip("/")
        self._timeout = float(timeout)
        self._client = client

    async def search(self, query: str, count: int) -> list[SearchResult]:
        data = await self._post(
            "/v1/tools/search",
            {"query": query, "count": count, "need_content": False},
        )
        raw = data.get("results")
        if not isinstance(raw, list):
            return []
        results: list[SearchResult] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            results.append(
                SearchResult(
                    title=str(item.get("title") or ""),
                    url=str(item.get("url") or ""),
                    summary=str(item.get("summary") or item.get("snippet") or ""),
                    date=optional_str(item.get("date")),
                    site=optional_str(item.get("site_name")),
                    score=optional_float(item.get("rerank_score")),
                    authority=optional_int(item.get("authority")),
                )
            )
        return results

    async def fetch(self, url: str) -> FetchResult:
        data = await self._post("/v1/tools/fetch", {"url": url})
        return FetchResult(
            title=str(data.get("title") or url),
            content=str(data.get("content") or ""),
        )

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with http_client_scope(self._client, timeout=self._timeout) as http:
            try:
                response = await http.post(
                    f"{self._base_url}{path}",
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                    timeout=self._timeout,
                )
            except httpx.TimeoutException:
                raise ProviderError("timeout", "DeepSeek 搜索服务请求超时") from None
            except httpx.HTTPError as exc:
                raise ProviderError(
                    "network", f"DeepSeek 搜索服务不可达: {exc.__class__.__name__}"
                ) from None

        if not 200 <= response.status_code < 300:
            raise http_error(response.status_code, provider=self.label)
        try:
            body = response.json()
        except ValueError:
            raise ProviderError("api", "DeepSeek 搜索服务响应格式异常") from None
        if not isinstance(body, dict):
            raise ProviderError("api", "DeepSeek 搜索服务响应格式异常")
        return body
