"""DeepSeek / Tavily 搜索 provider 的请求与响应映射测试。"""

import json

import httpx
import pytest
from agent_runtime.web_search.base import ProviderError
from agent_runtime.web_search.deepseek import DeepSeekProvider
from agent_runtime.web_search.tavily import TavilyProvider


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_deepseek_search_request_and_mapping():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "标题",
                        "url": "https://example.com/a",
                        "summary": "摘要",
                        "snippet": "短摘要",
                        "date": "2026-06-01T00:00:00+00:00",
                        "site_name": "Example",
                        "authority": 3,
                        "rerank_score": 2.4,
                    }
                ]
            },
        )

    async with _client(handler) as client:
        provider = DeepSeekProvider("ds-key", client=client)
        results = await provider.search("查询", 3)

    assert seen["url"] == "https://api.deepseek.com/v1/tools/search"
    assert seen["auth"] == "Bearer ds-key"
    assert seen["body"] == {"query": "查询", "count": 3, "need_content": False}
    assert len(results) == 1
    assert results[0].title == "标题"
    assert results[0].url == "https://example.com/a"
    assert results[0].summary == "摘要"
    assert results[0].date == "2026-06-01T00:00:00+00:00"
    assert results[0].site == "Example"
    assert results[0].authority == 3
    assert results[0].score == 2.4


async def test_deepseek_search_falls_back_to_snippet_and_unknown_authority():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "只有 snippet",
                        "url": "https://example.com/b",
                        "snippet": "短摘要",
                        "authority": -1,
                    }
                ]
            },
        )

    async with _client(handler) as client:
        results = await DeepSeekProvider("k", client=client).search("q", 1)

    assert results[0].summary == "短摘要"
    assert results[0].authority is None
    assert results[0].score is None


async def test_deepseek_fetch_mapping():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"title": "文章标题", "content": "# 文章\n\n正文"},
        )

    async with _client(handler) as client:
        result = await DeepSeekProvider("k", client=client).fetch("https://example.com/a")

    assert seen["url"] == "https://api.deepseek.com/v1/tools/fetch"
    assert seen["body"] == {"url": "https://example.com/a"}
    assert result.title == "文章标题"
    assert result.content == "# 文章\n\n正文"


@pytest.mark.parametrize(
    "status, kind",
    [
        (401, "auth"),
        (402, "quota"),
        (403, "forbidden"),
        (429, "rate_limit"),
        (500, "api"),
    ],
)
async def test_deepseek_error_classification(status, kind):
    def handler(request):
        return httpx.Response(status, json={"error": {"message": "boom"}})

    async with _client(handler) as client:
        with pytest.raises(ProviderError) as exc:
            await DeepSeekProvider("k", client=client).search("q", 1)
    assert exc.value.kind == kind
    assert "DeepSeek" in str(exc.value)


async def test_deepseek_timeout_classification():
    def handler(request):
        raise httpx.ReadTimeout("timeout")

    async with _client(handler) as client:
        with pytest.raises(ProviderError) as exc:
            await DeepSeekProvider("k", client=client).search("q", 1)
    assert exc.value.kind == "timeout"


async def test_tavily_search_request_and_mapping():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Tavily 结果",
                        "url": "https://example.com/t",
                        "content": "内容摘要",
                        "score": 0.91,
                        "published_date": "2026-01-15",
                    }
                ]
            },
        )

    async with _client(handler) as client:
        results = await TavilyProvider("tvly-key", client=client).search("查询", 4)

    assert seen["url"] == "https://api.tavily.com/search"
    assert seen["auth"] == "Bearer tvly-key"
    assert seen["body"] == {
        "query": "查询",
        "max_results": 4,
        "search_depth": "basic",
        "include_answer": False,
        "include_raw_content": False,
    }
    assert results[0].title == "Tavily 结果"
    assert results[0].summary == "内容摘要"
    assert results[0].date == "2026-01-15"
    assert results[0].score == 0.91
    assert results[0].site is None
    assert results[0].authority is None


async def test_tavily_extract_maps_raw_content_and_derives_title():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://example.com/t",
                        "raw_content": "# 页面标题\n\n正文内容",
                    }
                ],
                "failed_results": [],
            },
        )

    async with _client(handler) as client:
        result = await TavilyProvider("k", client=client).fetch("https://example.com/t")

    assert seen["url"] == "https://api.tavily.com/extract"
    assert seen["body"] == {
        "urls": ["https://example.com/t"],
        "extract_depth": "basic",
        "format": "markdown",
    }
    assert result.title == "页面标题"
    assert result.content.startswith("# 页面标题")


async def test_tavily_extract_title_falls_back_to_url_without_heading():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://example.com/no-heading",
                        "raw_content": "没有标题的正文",
                    }
                ]
            },
        )

    async with _client(handler) as client:
        result = await TavilyProvider("k", client=client).fetch("https://example.com/no-heading")
    assert result.title == "https://example.com/no-heading"


async def test_tavily_extract_failed_results_are_errors():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "results": [],
                "failed_results": [{"url": "https://example.com/x", "error": "页面被反爬拦截"}],
            },
        )

    async with _client(handler) as client:
        with pytest.raises(ProviderError) as exc:
            await TavilyProvider("k", client=client).fetch("https://example.com/x")
    assert exc.value.kind == "api"
    assert "页面被反爬拦截" in str(exc.value)


@pytest.mark.parametrize(
    "status, kind",
    [
        (400, "invalid"),
        (401, "auth"),
        (403, "forbidden"),
        (429, "rate_limit"),
        (504, "timeout"),
        (503, "api"),
    ],
)
async def test_tavily_error_classification(status, kind):
    def handler(request):
        return httpx.Response(status, json={"detail": "boom"})

    async with _client(handler) as client:
        with pytest.raises(ProviderError) as exc:
            await TavilyProvider("k", client=client).search("q", 1)
    assert exc.value.kind == kind
    assert "Tavily" in str(exc.value)


async def test_tavily_timeout_classification():
    def handler(request):
        raise httpx.ReadTimeout("timeout")

    async with _client(handler) as client:
        with pytest.raises(ProviderError) as exc:
            await TavilyProvider("k", client=client).search("q", 1)
    assert exc.value.kind == "timeout"
