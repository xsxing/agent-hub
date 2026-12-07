"""联网搜索 provider 抽象：统一结果形状、错误与协议。

DeepSeek 与 Tavily 的响应字段不同，工具层只依赖这里的 ``SearchResult`` /
``FetchResult``，不感知具体 provider。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class SearchResult:
    """一条归一化后的搜索结果。"""

    title: str
    url: str
    summary: str
    date: str | None = None
    site: str | None = None
    score: float | None = None
    authority: int | None = None


@dataclass(frozen=True)
class FetchResult:
    """一次归一化后的网页抓取结果。"""

    title: str
    content: str


class ProviderError(Exception):
    """搜索/抓取服务的可读错误。

    ``kind`` 只用于测试与日志分类，不返回给模型；模型看到的是中文消息。
    """

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class SearchProvider(Protocol):
    """搜索服务协议；两个方法都是异步只读操作。"""

    name: str

    async def search(self, query: str, count: int) -> list[SearchResult]: ...

    async def fetch(self, url: str) -> FetchResult: ...


def optional_str(value: Any) -> str | None:
    """把可空字段归一成非空字符串或 None。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def optional_float(value: Any) -> float | None:
    """把可空数字归一成 float 或 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def optional_int(value: Any) -> int | None:
    """把可空整数归一成 int 或 None；未知值（负数）按 None 处理。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def http_error(status: int, *, provider: str) -> ProviderError:
    """把上游 HTTP 状态码映射成可读的中文 ProviderError。"""
    if status == 400:
        return ProviderError("invalid", f"{provider} 搜索服务请求参数不合法（HTTP 400）")
    if status == 401:
        return ProviderError("auth", f"{provider} 搜索服务认证失败，请检查 API Key")
    if status == 402:
        return ProviderError("quota", f"{provider} 搜索服务余额不足")
    if status == 403:
        return ProviderError("forbidden", f"{provider} 搜索服务拒绝访问")
    if status == 404:
        return ProviderError("not_found", f"{provider} 未找到可抓取的内容")
    if status in (408, 504):
        return ProviderError("timeout", f"{provider} 搜索服务请求超时")
    if status == 413:
        return ProviderError("invalid", f"{provider} 搜索请求体过大")
    if status == 429:
        return ProviderError("rate_limit", f"{provider} 搜索服务请求过于频繁，请稍后再试")
    if 500 <= status < 600:
        return ProviderError("api", f"{provider} 搜索服务暂时不可用（HTTP {status}）")
    return ProviderError("api", f"{provider} 搜索服务返回异常状态（HTTP {status}）")
