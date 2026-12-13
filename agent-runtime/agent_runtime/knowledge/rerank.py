"""交叉编码器重排客户端：TEI / Infinity ``/rerank``，惰性构造。

平台启动不调用这里；只有检索请求在配置了 ``AGENT_RERANK_BASE_URL`` 时才创建
客户端。``AGENT_RERANK_PROVIDER`` 选择服务类型：``tei``（默认，GPU 最快）或
``infinity``（支持 arm64/CPU）。两者使用同一模型时排序效果一致；未配置、不可达、
超时或响应非法都抛 :class:`RerankUnavailable`，由检索层降级为融合结果，不向
客户端泄漏服务地址或密钥。
"""

from __future__ import annotations

import asyncio
import math
import threading
import weakref
from typing import Any, Protocol

from ..framework.config import Settings

RERANK_UNAVAILABLE_MESSAGE = "重排服务不可用或超时，已返回融合检索结果"


class RerankUnavailable(Exception):
    """重排未配置、服务不可达、超时或响应非法。"""


class RerankProvider(Protocol):
    async def rerank(self, query: str, documents: list[str]) -> list[float]: ...


class _HTTPRerankProvider:
    """两种 provider 共用的 HTTP 客户端生命周期与错误映射。"""

    def __init__(
        self,
        base_url: str,
        model: str = "BAAI/bge-reranker-v2-m3",
        *,
        timeout: int = 15,
        client: Any | None = None,
    ):
        if client is not None:
            self._client = client
            self._owned = False
        else:
            import httpx

            self._client = httpx.AsyncClient(
                base_url=base_url.rstrip("/"),
                timeout=timeout,
            )
            self._owned = True
        self.model = model

    async def _post(self, body: dict[str, Any]) -> Any:
        try:
            response = await self._client.post("/rerank", json=body)
            response.raise_for_status()
            return response.json()
        except Exception:
            # 不把 URL / key / 原始异常带到客户端
            raise RerankUnavailable(RERANK_UNAVAILABLE_MESSAGE) from None

    async def aclose(self) -> None:
        if self._owned:
            await self._client.aclose()


class TEIRerankProvider(_HTTPRerankProvider):
    """调用 TEI ``{base_url}/rerank``（``texts`` + ``raw_scores``）。"""

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        payload = await self._post(
            {
                "model": self.model,
                "query": query,
                "texts": documents,
                "raw_scores": False,
            }
        )
        return parse_rerank_response(payload, len(documents))


class InfinityRerankProvider(_HTTPRerankProvider):
    """调用 Infinity ``{base_url}/rerank``（``documents`` + ``relevance_score``）。"""

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        payload = await self._post(
            {
                "model": self.model,
                "query": query,
                "documents": documents,
                "top_n": len(documents),
            }
        )
        return parse_rerank_response(payload, len(documents))


def parse_rerank_response(payload: Any, expected: int) -> list[float]:
    """把 TEI / Infinity 的响应解析成与输入等长的分数列表。

    支持 ``[{"index": 0, "score": 0.9}, ...]``、``{"results": [...]}``
    （Infinity 用 ``relevance_score``）以及直接按输入顺序返回的
    ``[0.9, ...]`` / ``{"scores": [...]}``。
    """
    items = _extract_items(payload)
    if items is None:
        raise RerankUnavailable(RERANK_UNAVAILABLE_MESSAGE)
    if len(items) != expected:
        raise RerankUnavailable(RERANK_UNAVAILABLE_MESSAGE)

    if all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in items):
        return [float(item) for item in items]

    scores: list[float | None] = [None] * expected
    for item in items:
        if not isinstance(item, dict):
            raise RerankUnavailable(RERANK_UNAVAILABLE_MESSAGE)
        index = item.get("index")
        score = item.get("score")
        if score is None:
            score = item.get("relevance_score")
        if (
            not isinstance(index, int)
            or isinstance(index, bool)
            or not 0 <= index < expected
            or not isinstance(score, (int, float))
            or isinstance(score, bool)
        ):
            raise RerankUnavailable(RERANK_UNAVAILABLE_MESSAGE)
        if scores[index] is not None:
            raise RerankUnavailable(RERANK_UNAVAILABLE_MESSAGE)
        scores[index] = float(score)

    if any(score is None for score in scores):
        raise RerankUnavailable(RERANK_UNAVAILABLE_MESSAGE)
    return [float(score) for score in scores]  # type: ignore[arg-type]


def _extract_items(payload: Any) -> list[Any] | None:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("results", "data", "scores"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return None


def build_rerank_input(filename: str, heading_path: str, content: str) -> str:
    """构造带文件名与标题路径的重排输入，避免只看到孤立片段。"""
    parts = [f"文档：{filename}"]
    if heading_path:
        parts.append(f"章节：{heading_path}")
    parts.append(content)
    return "\n".join(parts)


def rank_by_scores(
    candidates: list[dict[str, Any]],
    scores: list[float],
    *,
    min_score: float = 0.0,
) -> list[dict[str, Any]]:
    """写入 ``rerank_score``、按分数降序排序并按阈值过滤；不修改输入。"""
    if len(candidates) != len(scores):
        raise RerankUnavailable(RERANK_UNAVAILABLE_MESSAGE)
    ranked: list[dict[str, Any]] = []
    for candidate, score in zip(candidates, scores, strict=True):
        value = float(score)
        if not math.isfinite(value):
            raise RerankUnavailable(RERANK_UNAVAILABLE_MESSAGE)
        item = dict(candidate)
        item["rerank_score"] = min(1.0, max(0.0, value))
        ranked.append(item)
    ranked.sort(key=lambda item: item["rerank_score"], reverse=True)
    if min_score > 0:
        ranked = [item for item in ranked if item["rerank_score"] >= min_score]
    return ranked


# provider 缓存按事件循环隔离：httpx.AsyncClient 绑定创建它的事件循环。
_reranker_cache: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[Any, ...], RerankProvider]
] = weakref.WeakKeyDictionary()
_reranker_cache_lock = threading.Lock()


def reset_provider_cache() -> None:
    """清空缓存（测试隔离用）。"""
    with _reranker_cache_lock:
        _reranker_cache.clear()


async def close_provider_cache() -> None:
    """关闭当前事件循环缓存的客户端；应用 shutdown 时调用。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    with _reranker_cache_lock:
        cache = _reranker_cache.pop(loop, {})
        providers = list(cache.values())
    for provider in providers:
        aclose = getattr(provider, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception:  # noqa: BLE001 - shutdown 不应因单个客户端失败而中断
                pass


def get_reranker(app_config: dict[str, Any] | None, settings: Settings) -> RerankProvider | None:
    """取 provider：测试注入优先；未配置 ``rerank_base_url`` 返回 ``None``。"""
    config = app_config or {}
    if "RERANK_PROVIDER" in config:
        return config["RERANK_PROVIDER"]
    base_url = getattr(settings, "rerank_base_url", "") or ""
    if not base_url:
        return None
    provider = (getattr(settings, "rerank_provider", "tei") or "tei").strip().lower()
    provider_cls = InfinityRerankProvider if provider == "infinity" else TEIRerankProvider
    model = getattr(settings, "rerank_model", "BAAI/bge-reranker-v2-m3")
    timeout = getattr(settings, "rerank_timeout", 15)

    def build() -> RerankProvider:
        return provider_cls(base_url=base_url, model=model, timeout=timeout)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # 同步测试调用：没有事件循环时不缓存，保持原有行为。
        return build()

    key = (provider, base_url, model, timeout)
    with _reranker_cache_lock:
        cache = _reranker_cache.get(loop)
        if cache is None:
            cache = {}
            _reranker_cache[loop] = cache
        reranker = cache.get(key)
        if reranker is None:
            reranker = build()
            cache[key] = reranker
        return reranker
