"""联网搜索 provider 选择与 Key 解析。

搜索 provider 与对话模型解耦：``auto`` 下 DeepSeek 对话模型默认用 DeepSeek，
其他模型在配置 Tavily Key 时用 Tavily；显式 provider 强制覆盖。Key 解析顺序
见 ``deepseek_key``，GLM/custom 的模型 Key 不会被当作 DeepSeek Key。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlparse

from ..framework.config import Settings

VALID_PROVIDERS = ("auto", "deepseek", "tavily")


@dataclass(frozen=True)
class ResolvedProvider:
    """一次运行实际使用的搜索服务与凭据；只在请求级对象中传递。"""

    name: str
    api_key: str
    base_url: str
    timeout: float
    default_count: int
    max_count: int
    fetch_max_chars: int


def is_deepseek_chat(provider: str | None, base_url: str | None) -> bool:
    """判断对话模型是否使用 DeepSeek（含 custom + 官方 base URL）。"""
    if (provider or "").strip().lower() == "deepseek":
        return True
    host = (urlparse(base_url or "").hostname or "").lower()
    return host == "api.deepseek.com"


def deepseek_key(
    settings: Settings,
    *,
    is_deepseek: bool,
    llm_api_key: str | None,
    env: Mapping[str, str] | None = None,
) -> str:
    """按专用 Key → DeepSeek 模型 Key → DEEPSEEK_API_KEY 的顺序解析。"""
    key = (settings.web_search_deepseek_api_key or "").strip()
    if not key and is_deepseek:
        key = (llm_api_key or "").strip()
    if not key:
        key = (env if env is not None else os.environ).get("DEEPSEEK_API_KEY", "").strip()
    return key


def resolve_provider(
    settings: Settings,
    *,
    llm_provider: str | None = None,
    llm_base_url: str | None = None,
    llm_api_key: str | None = None,
    env: Mapping[str, str] | None = None,
) -> ResolvedProvider | None:
    """解析本次运行应使用的搜索 provider；不可用时返回 None。"""
    if not settings.web_search_enabled:
        return None

    mode = (settings.web_search_provider or "auto").strip().lower()
    if mode not in VALID_PROVIDERS:
        raise ValueError(f"未知的联网搜索 provider: {settings.web_search_provider!r}")

    is_deepseek = is_deepseek_chat(llm_provider, llm_base_url)
    ds_key = deepseek_key(settings, is_deepseek=is_deepseek, llm_api_key=llm_api_key, env=env)
    tavily_key = (settings.web_search_tavily_api_key or "").strip()

    if mode == "deepseek":
        name = "deepseek" if ds_key else None
    elif mode == "tavily":
        name = "tavily" if tavily_key else None
    elif is_deepseek and ds_key:
        name = "deepseek"
    elif tavily_key:
        name = "tavily"
    else:
        name = None

    if name == "deepseek":
        return ResolvedProvider(
            name="deepseek",
            api_key=ds_key,
            base_url=settings.web_search_deepseek_base_url,
            timeout=float(settings.web_search_timeout),
            default_count=settings.web_search_count,
            max_count=settings.web_search_max_count,
            fetch_max_chars=settings.web_fetch_max_chars,
        )
    if name == "tavily":
        return ResolvedProvider(
            name="tavily",
            api_key=tavily_key,
            base_url=settings.web_search_tavily_base_url,
            timeout=float(settings.web_search_timeout),
            default_count=settings.web_search_count,
            max_count=settings.web_search_max_count,
            fetch_max_chars=settings.web_fetch_max_chars,
        )
    return None
