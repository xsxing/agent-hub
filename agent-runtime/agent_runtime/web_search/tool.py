"""运行时联网搜索工具：``web_search`` 与 ``read_url``（全异步、只读）。

工具只依赖 ``ToolContext.extra["web_search"]`` 里的 ``ResolvedProvider``；
Key 不进入工具 schema、事件或 meta。测试可通过 ``extra["web_search_provider"]``
注入假 provider。
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

from ..framework.models import Observation, ToolSpec
from ..framework.tools import ToolContext
from ..prompt_security import wrap_data
from .base import ProviderError, SearchProvider, SearchResult
from .deepseek import DeepSeekProvider
from .resolver import ResolvedProvider
from .tavily import TavilyProvider

logger = logging.getLogger(__name__)

SUMMARY_MAX_CHARS = 1200
MAX_URL_CHARS = 8192
MAX_QUERY_CHARS = 128
TOOL_NAMES = frozenset({"web_search", "read_url"})


def build_provider(resolved: ResolvedProvider) -> SearchProvider:
    """按解析结果构造 provider 客户端。"""
    if resolved.name == "deepseek":
        return DeepSeekProvider(resolved.api_key, resolved.base_url, timeout=resolved.timeout)
    if resolved.name == "tavily":
        return TavilyProvider(resolved.api_key, resolved.base_url, timeout=resolved.timeout)
    raise ProviderError("api", f"不支持的搜索服务: {resolved.name}")


def _specs() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="web_search",
            description=(
                "联网搜索最新公开信息，返回带编号的标题、URL 与摘要。"
                "需要时效性、事实核查或公司/行业背景时使用；"
                "引用结果时保留工具返回的来源链接。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "检索问题，1-128 字符",
                    },
                    "count": {
                        "type": "integer",
                        "description": "返回结果数，1-10；省略时使用服务端默认值",
                    },
                },
                "required": ["query"],
            },
            source="web_search",
        ),
        ToolSpec(
            name="read_url",
            description=(
                "抓取指定网页并返回 Markdown 正文。"
                "先用 web_search 找到 URL，再按需读取页面详细内容。"
            ),
            parameters={
                "type": "object",
                "properties": {"url": {"type": "string", "description": "要抓取的 http/https URL"}},
                "required": ["url"],
            },
            source="web_search",
        ),
    ]


def _truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def _clamp_count(value: Any, default_count: int, max_count: int) -> int:
    maximum = max(1, int(max_count))
    default = max(1, min(int(default_count), maximum))
    if value is None or isinstance(value, bool):
        return default
    try:
        number = int(value)
    except TypeError, ValueError:
        return default
    return max(1, min(number, maximum))


def _format_results(provider_name: str, results: list[SearchResult]) -> str:
    lines = [f"以下是 {provider_name} 的搜索结果（按相关度排序）。引用时请使用原始 URL。"]
    for index, item in enumerate(results, 1):
        lines.append(f"[{index}] {item.title or '(无标题)'}")
        if item.url:
            lines.append(f"    URL: {item.url}")
        metadata: list[str] = []
        if item.date:
            metadata.append(f"日期: {item.date}")
        if item.site:
            metadata.append(f"站点: {item.site}")
        if item.score is not None:
            metadata.append(f"相关度: {item.score:g}")
        if item.authority is not None:
            metadata.append(f"权威度: {item.authority}")
        if metadata:
            lines.append("    " + " · ".join(metadata))
        summary = _truncate(item.summary, SUMMARY_MAX_CHARS)
        if summary:
            lines.append(f"    {summary}")
    return "\n".join(lines)


def _result_meta(results: list[SearchResult]) -> list[dict[str, Any]]:
    """只保留引用信息；摘要正文不进入 meta/事件。"""
    return [
        {
            "title": item.title,
            "url": item.url,
            "date": item.date,
            "site": item.site,
            "score": item.score,
            "authority": item.authority,
        }
        for item in results
    ]


def _validate_url(value: Any) -> tuple[str | None, str | None]:
    if not isinstance(value, str) or not value.strip():
        return None, "url 必须是非空字符串"
    url = value.strip()
    if len(url) > MAX_URL_CHARS:
        return None, f"url 过长（最多 {MAX_URL_CHARS} 字符）"
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        return None, "url 必须以 http:// 或 https:// 开头"
    if not parsed.hostname:
        return None, "url 缺少主机名"
    if parsed.username or parsed.password:
        return None, "url 不能包含用户名或密码"
    return url, None


class WebSearchToolSource:
    """联网搜索工具源；provider 按需从 ToolContext 解析。"""

    name = "web_search"

    def __init__(self, provider: SearchProvider | None = None):
        # 仅供测试显式注入；生产路径从 ctx.extra 解析。
        self._provider_override = provider

    async def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        if self._provider_override is None and not self._has_provider(ctx):
            return []
        return _specs()

    async def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        if spec.name not in TOOL_NAMES:
            return Observation(ok=False, text=f"未知工具: {spec.name}")
        provider = None
        try:
            provider = self._provider(ctx)
            if spec.name == "web_search":
                return await self._execute_search(provider, arguments, ctx)
            return await self._execute_fetch(provider, arguments, ctx)
        except ProviderError as exc:
            meta = {"provider": provider.name} if provider is not None else {}
            return Observation(ok=False, text=str(exc), meta=meta)
        except Exception as exc:  # noqa: BLE001 - 工具失败不能拖垮会话
            logger.exception("联网搜索工具执行失败: %s", spec.name)
            return Observation(ok=False, text=f"联网搜索失败: {exc.__class__.__name__}")

    @staticmethod
    def _has_provider(ctx: ToolContext) -> bool:
        return isinstance(ctx.extra.get("web_search"), ResolvedProvider) or (
            ctx.extra.get("web_search_provider") is not None
        )

    def _provider(self, ctx: ToolContext) -> SearchProvider:
        if self._provider_override is not None:
            return self._provider_override
        injected = ctx.extra.get("web_search_provider")
        if injected is not None:
            return injected
        resolved = ctx.extra.get("web_search")
        if not isinstance(resolved, ResolvedProvider):
            raise ProviderError("api", "联网搜索未启用")
        return build_provider(resolved)

    def _limits(self, ctx: ToolContext) -> tuple[int, int, int]:
        resolved = ctx.extra.get("web_search")
        if isinstance(resolved, ResolvedProvider):
            return resolved.default_count, resolved.max_count, resolved.fetch_max_chars
        return 5, 10, 12000

    async def _execute_search(
        self, provider: SearchProvider, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            return Observation(ok=False, text="query 必须是非空字符串")
        query = query.strip()
        if len(query) > MAX_QUERY_CHARS:
            return Observation(ok=False, text=f"query 过长（最多 {MAX_QUERY_CHARS} 字符）")
        default_count, max_count, _ = self._limits(ctx)
        count = _clamp_count(arguments.get("count"), default_count, max_count)
        results = await provider.search(query, count)
        if not results:
            return Observation(ok=False, text="未找到相关网页")
        meta_results = _result_meta(results)
        return Observation(
            ok=True,
            # 搜索结果属于不可信数据；标题、URL、摘要与编号保持在数据块内。
            text=wrap_data(
                _format_results(provider.name, results),
                source="web_search",
                trust="untrusted",
                attrs={"provider": provider.name},
            ),
            data={"results": meta_results},
            meta={"provider": provider.name, "results": meta_results},
        )

    async def _execute_fetch(
        self, provider: SearchProvider, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        url, error = _validate_url(arguments.get("url"))
        if error:
            return Observation(ok=False, text=error)
        assert url is not None
        result = await provider.fetch(url)
        _, _, fetch_max_chars = self._limits(ctx)
        content = result.content or ""
        truncated = len(content) > fetch_max_chars
        if truncated:
            content = content[:fetch_max_chars].rstrip() + "\n\n[正文已截断，仅显示前部分内容]"
        title = result.title or url
        text = f"# {title}\nURL: {url}\n\n{content}"
        return Observation(
            ok=True,
            # 网页正文属于不可信数据；原始 URL 与截断标记保留在数据块内。
            text=wrap_data(
                text,
                source="read_url",
                trust="untrusted",
                attrs={"url": url, "title": title},
            ),
            data={
                "url": url,
                "title": title,
                "chars": len(content),
                "truncated": truncated,
            },
            meta={
                "provider": provider.name,
                "url": url,
                "title": title,
                "chars": len(content),
                "truncated": truncated,
            },
        )
