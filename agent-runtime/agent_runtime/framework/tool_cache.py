"""进程内工具结果缓存与幂等重放存储。

设计要点：
- 只缓存成功结果；写/破坏性/审批受限调用由运行时绕过；
- 键包含 session_id、工具名、规范 JSON 参数、来源/信任与版本；
- 有界 LRU + TTL（monotonic 时钟），无第三方依赖；
- 写工具执行后按 session_id 清空读缓存，避免读到过期只读结果。
"""

from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .models import Observation


def canonical_arguments(arguments: Any) -> str | None:
    """把工具参数序列化为稳定 JSON 字符串；不可序列化时返回 None（绕过缓存）。"""
    if not isinstance(arguments, dict):
        return None
    try:
        return json.dumps(
            arguments,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
    except TypeError, ValueError:
        return None


def cache_key(
    *,
    session_id: str,
    tool_name: str,
    arguments: Any,
    source: str | None,
    trust: str | None,
    version: str | None = None,
) -> tuple[Any, ...] | None:
    """构造缓存/幂等键；参数不可规范化时返回 None。"""
    args = canonical_arguments(arguments)
    if args is None:
        return None
    return (session_id, tool_name, args, source or "", trust or "", version or "")


@dataclass
class _Entry:
    observation: Observation
    expires_at: float


class ToolResultCache:
    """线程安全、有界、带 TTL 的进程内 Observation 缓存。"""

    def __init__(
        self,
        max_entries: int = 256,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._max_entries = max(1, int(max_entries))
        self._clock = clock or time.monotonic
        self._entries: OrderedDict[tuple[Any, ...], _Entry] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        self.stores = 0

    @property
    def max_entries(self) -> int:
        return self._max_entries

    def set_max_entries(self, max_entries: int) -> None:
        limit = max(1, int(max_entries))
        with self._lock:
            self._max_entries = limit
            self._evict_locked()

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired_locked()
            return len(self._entries)

    def get(self, key: tuple[Any, ...]) -> Observation | None:
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self.misses += 1
                return None
            if entry.expires_at <= now:
                self._entries.pop(key, None)
                self.misses += 1
                return None
            self._entries.move_to_end(key)
            self.hits += 1
            return entry.observation.model_copy(deep=True)

    def put(self, key: tuple[Any, ...], observation: Observation, ttl: float) -> bool:
        if ttl <= 0:
            return False
        now = self._clock()
        with self._lock:
            self._entries[key] = _Entry(
                observation=observation.model_copy(deep=True),
                expires_at=now + float(ttl),
            )
            self._entries.move_to_end(key)
            self.stores += 1
            self._evict_locked(now)
        return True

    def invalidate_session(self, session_id: str) -> int:
        """删除某个会话的全部条目（写工具执行后调用）。"""
        with self._lock:
            keys = [key for key in self._entries if key and key[0] == session_id]
            for key in keys:
                self._entries.pop(key, None)
            return len(keys)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def stats(self) -> dict[str, int]:
        with self._lock:
            self._purge_expired_locked()
            return {
                "entries": len(self._entries),
                "max_entries": self._max_entries,
                "hits": self.hits,
                "misses": self.misses,
                "stores": self.stores,
            }

    def _purge_expired_locked(self) -> None:
        now = self._clock()
        expired = [key for key, entry in self._entries.items() if entry.expires_at <= now]
        for key in expired:
            self._entries.pop(key, None)

    def _evict_locked(self, now: float | None = None) -> None:
        if now is not None:
            expired = [key for key, entry in self._entries.items() if entry.expires_at <= now]
            for key in expired:
                self._entries.pop(key, None)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)


_READ_CACHE = ToolResultCache()
_IDEMPOTENCY_CACHE = ToolResultCache()


def get_read_cache() -> ToolResultCache:
    return _READ_CACHE


def get_idempotency_cache() -> ToolResultCache:
    return _IDEMPOTENCY_CACHE


def set_cache_capacity(max_entries: int) -> None:
    """按当前配置更新两个缓存的容量上限。"""
    if max_entries <= 0:
        return
    _READ_CACHE.set_max_entries(max_entries)
    _IDEMPOTENCY_CACHE.set_max_entries(max_entries)


def reset_tool_caches(
    *,
    max_entries: int = 256,
    clock: Callable[[], float] | None = None,
) -> None:
    """重置全局缓存（测试隔离/运维排障用）。"""
    global _READ_CACHE, _IDEMPOTENCY_CACHE
    _READ_CACHE = ToolResultCache(max_entries, clock=clock)
    _IDEMPOTENCY_CACHE = ToolResultCache(max_entries, clock=clock)


__all__ = [
    "ToolResultCache",
    "cache_key",
    "canonical_arguments",
    "get_idempotency_cache",
    "get_read_cache",
    "reset_tool_caches",
    "set_cache_capacity",
]
