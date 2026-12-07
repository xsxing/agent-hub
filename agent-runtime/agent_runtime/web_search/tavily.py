"""Tavily Search / Extract provider。

Tavily 的 Search 返回 ``content`` 摘要、``published_date`` 与 ``score``；
Extract 返回 ``raw_content``，不返回标题，标题从正文首个 Markdown 标题推导。
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from ..mcp_tools import http_client_scope
from .base import (
    FetchResult,
    ProviderError,
    SearchResult,
    http_error,
    optional_float,
    optional_str,
)

_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.+?)\s*$", re.MULTILINE)


def _title_from_markdown(content: str) -> str:
    """从 Markdown 正文提取首个标题；没有标题返回空串。"""
    match = _HEADING_RE.search(content)
    return match.group(1).strip() if match else ""


class TavilyProvider:
    """Tavily Search/Extract API 的异步客户端。"""

    name = "tavily"
    label = "Tavily"

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.tavily.com",
        timeout: float = 15.0,
        client: httpx.AsyncClient | None = None,
    ):
        self._api_key = api_key
        self._base_url = (base_url or "https://api.tavily.com").rstrip("/")
        self._timeout = float(timeout)
        self._client = client

    async def search(self, query: str, count: int) -> list[SearchResult]:
        data = await self._post(
            "/search",
            {
                "query": query,
                "max_results": count,
                "search_depth": "basic",
                "include_answer": False,
                "include_raw_content": False,
            },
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
                    summary=str(item.get("content") or ""),
                    date=optional_str(item.get("published_date")),
                    score=optional_float(item.get("score")),
                )
            )
        return results

    async def fetch(self, url: str) -> FetchResult:
        data = await self._post(
            "/extract",
            {"urls": [url], "extract_depth": "basic", "format": "markdown"},
        )
        raw = data.get("results")
        if not isinstance(raw, list) or not raw:
            detail = ""
            failed = data.get("failed_results")
            if isinstance(failed, list) and failed and isinstance(failed[0], dict):
                detail = str(failed[0].get("error") or "").strip()
            suffix = f": {detail}" if detail else ""
            raise ProviderError("api", f"Tavily 网页抓取失败{suffix}")
        first = raw[0]
        if not isinstance(first, dict):
            raise ProviderError("api", "Tavily 抓取结果格式异常")
        content = str(first.get("raw_content") or "")
        if not content.strip():
            raise ProviderError("api", "Tavily 未返回可读正文")
        return FetchResult(title=_title_from_markdown(content) or url, content=content)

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
                raise ProviderError("timeout", "Tavily 搜索服务请求超时") from None
            except httpx.HTTPError as exc:
                raise ProviderError(
                    "network", f"Tavily 搜索服务不可达: {exc.__class__.__name__}"
                ) from None

        if not 200 <= response.status_code < 300:
            raise http_error(response.status_code, provider=self.label)
        try:
            body = response.json()
        except ValueError:
            raise ProviderError("api", "Tavily 搜索服务响应格式异常") from None
        if not isinstance(body, dict):
            raise ProviderError("api", "Tavily 搜索服务响应格式异常")
        return body
