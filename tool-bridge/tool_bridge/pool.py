"""Tool Bridge 进程内的原生异步 MCP 会话池。

MCP SDK 的 ``streamable_http_client`` / ``ClientSession`` 内部使用 anyio 任务组，
进入和退出必须在同一个 asyncio Task 里。因此每个池条目有一个常驻 worker Task：
由它进入/退出连接上下文，其他协程通过队列提交操作。所有会话与调用都发生在
服务自身的事件循环内，池状态由 ``asyncio.Lock`` 保护。

几个关键约束：

* 同一个 ``(MCP URL, token 哈希)`` 只建立并初始化一次 ``ClientSession``，后续调用复用它。
* token 只以 sha256 哈希作为键；日志只记 URL 主机，不记 token 或哈希。
* 空闲回收、按 token 分桶与最大会话数的语义保持不变。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import threading
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
from mcp.client import ClientSession
from mcp.client.streamable_http import streamable_http_client

logger = logging.getLogger(__name__)

DEFAULT_MAX_SESSIONS = 100
DEFAULT_IDLE_SECONDS = 300.0
DEFAULT_MAX_PER_TOKEN = 1
DEFAULT_ACQUIRE_TIMEOUT = 10.0

# 无 token 时使用的固定池键（只用于允许匿名的调用）。
_ANONYMOUS = "anonymous"
# 关闭条目时等待 worker 自然收尾的时长；超时后强制取消。
_CLOSE_TIMEOUT = 2.0

_CLOSE = object()

# 连接的建立方式。默认实现是 Streamable HTTP；测试可以注入假的 connector。
# connector 只负责传输与 ClientSession，initialize 由池统一执行。
Connector = Callable[[str, str | None, float], AbstractAsyncContextManager[ClientSession]]
Operation = Callable[[ClientSession], Awaitable[Any]]


class McpPoolBusy(Exception):
    """等待可用 MCP 会话超时；调用方可映射为 503。"""


@dataclass(frozen=True)
class PoolConfig:
    """池配置；环境变量在首次创建池时读取。"""

    max_sessions: int = DEFAULT_MAX_SESSIONS
    idle_seconds: float = DEFAULT_IDLE_SECONDS
    max_per_token: int = DEFAULT_MAX_PER_TOKEN
    acquire_timeout: float = DEFAULT_ACQUIRE_TIMEOUT

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> PoolConfig:
        source = os.environ if environ is None else environ
        return cls(
            max_sessions=_read_int(
                source, "MCP_POOL_MAX_SESSIONS", DEFAULT_MAX_SESSIONS, minimum=0
            ),
            idle_seconds=_read_float(
                source, "MCP_POOL_IDLE_SECONDS", DEFAULT_IDLE_SECONDS, minimum=0.0
            ),
            max_per_token=_read_int(
                source, "MCP_POOL_MAX_PER_TOKEN", DEFAULT_MAX_PER_TOKEN, minimum=1
            ),
            acquire_timeout=_read_float(
                source,
                "MCP_POOL_ACQUIRE_TIMEOUT",
                DEFAULT_ACQUIRE_TIMEOUT,
                minimum=0.0,
            ),
        )


def _read_int(source: Mapping[str, str], name: str, default: int, *, minimum: int) -> int:
    raw = source.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except TypeError, ValueError:
        logger.warning("mcp pool: %s=%r 不是整数，回退默认值 %s", name, raw, default)
        return default
    if value < minimum:
        logger.warning("mcp pool: %s=%r 小于 %s，回退默认值 %s", name, raw, minimum, default)
        return default
    return value


def _read_float(source: Mapping[str, str], name: str, default: float, *, minimum: float) -> float:
    raw = source.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except TypeError, ValueError:
        logger.warning("mcp pool: %s=%r 不是数字，回退默认值 %s", name, raw, default)
        return default
    if value < minimum:
        logger.warning("mcp pool: %s=%r 小于 %s，回退默认值 %s", name, raw, minimum, default)
        return default
    return value


def token_hash(token: str | None) -> str:
    """把 token 转成池键里的哈希；无 token 用固定的 anonymous。"""
    if not token:
        return _ANONYMOUS
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _url_label(url: str) -> str:
    """日志里只出现主机名，避免把完整 URL/查询串写进去。"""
    try:
        return url.split("://", 1)[1].split("/", 1)[0]
    except IndexError:
        return url


@asynccontextmanager
async def streamable_http_connection(
    url: str, token: str | None, timeout: float
) -> AsyncIterator[ClientSession]:
    """默认 connector：建立 Streamable HTTP 传输并产出 ClientSession。"""
    headers = {"Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # trust_env=False：MCP 端点始终是内部服务，不能继承开发者 shell/系统里的
    # HTTP(S)_PROXY / ALL_PROXY。否则 127.0.0.1 会被代理转发，代理连不到本机
    # MCP 服务时返回 502，表现为"工具服务返回异常状态（HTTP 502）"。
    async with httpx2.AsyncClient(headers=headers, timeout=timeout, trust_env=False) as http:
        async with streamable_http_client(url, http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                yield session


@dataclass
class PoolStats:
    """池计数；只记数值，不记 token。"""

    created: int = 0
    hits: int = 0
    misses: int = 0
    evictions: int = 0
    errors: int = 0


class _Request:
    __slots__ = ("operation", "future")

    def __init__(self, operation: Operation, future: asyncio.Future[Any]):
        self.operation = operation
        self.future = future


class _Entry:
    """一个已建立（或正在建立）的 MCP 会话；只在所属事件循环内访问。"""

    def __init__(self, seq: int, url: str, token_digest: str, timeout: float, now: float):
        self.seq = seq
        self.url = url
        self.token_digest = token_digest
        self.timeout = timeout
        self.lock = asyncio.Lock()
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.worker: asyncio.Task[None] | None = None
        self.session: ClientSession | None = None
        self.last_used = now
        self.created_at = now
        self.dead = False
        # 池主动关闭该条目时置位；用于区分“我们取消了它”和“传输层自己取消了”。
        self.closing = False

    @property
    def key(self) -> tuple[str, str]:
        return (self.url, self.token_digest)


# 默认池按事件循环隔离：uvicorn、测试的 live_server 与每个 pytest 用例可能各自
# 使用不同的事件循环，池（以及其中的任务、锁与 future）不能跨循环复用。
_default_pools: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, McpConnectionPool] = (
    weakref.WeakKeyDictionary()
)
_default_pools_lock = threading.Lock()


class McpConnectionPool:
    """进程内、按事件循环隔离的 MCP 会话池。"""

    def __init__(
        self,
        config: PoolConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
        connector: Connector | None = None,
    ):
        self.config = config if config is not None else PoolConfig.from_env()
        self._clock = clock or time.monotonic
        self._connector = connector or streamable_http_connection

        # 保护池状态；创建/关闭会话等 I/O 操作在锁外执行，用预留计数避免超额创建。
        self._state_lock = asyncio.Lock()
        self._entries: dict[int, _Entry] = {}
        self._buckets: dict[tuple[str, str], list[_Entry]] = {}
        self._pending_by_key: dict[tuple[str, str], int] = {}
        self._creating = 0
        self._workers: set[asyncio.Task[None]] = set()
        self._wakeup: asyncio.Event | None = None
        self._seq = 0
        self._stats = PoolStats()

    # ---------- 对外异步接口 ----------

    async def run(
        self,
        url: str,
        token: str | None,
        operation: Operation,
        timeout: float = 10.0,
    ) -> Any:
        """在池里执行一次操作；由 McpClient 的异步方法调用。"""
        if self.config.max_sessions == 0:
            return await self._run_direct(url, token, operation, timeout)

        entry = await self._acquire(url, token, token_hash(token), timeout)
        try:
            return await self._execute(entry, operation)
        except asyncio.CancelledError:
            # 调用方被取消/超时，worker 可能还卡在请求里，需要强制取消。
            self._stats.errors += 1
            await self._evict(entry, force=True)
            raise
        except BaseException:
            # 服务端错误后 worker 已回到空闲状态；优雅关闭并发送会话终止。
            self._stats.errors += 1
            await self._evict(entry, force=False)
            raise
        finally:
            # 以下都是同步操作，中间没有 await，因此在单个事件循环内是原子的。
            entry.last_used = self._clock()
            entry.lock.release()
            self._wakeup_event().set()

    def snapshot(self) -> dict[str, int | float]:
        """返回池计数快照（只含数值，不含 token）。"""
        return {
            "entries": len(self._entries),
            "max_sessions": self.config.max_sessions,
            "max_per_token": self.config.max_per_token,
            "acquire_timeout": self.config.acquire_timeout,
            "created": self._stats.created,
            "hits": self._stats.hits,
            "misses": self._stats.misses,
            "evictions": self._stats.evictions,
            "errors": self._stats.errors,
        }

    async def close_all(self, timeout: float = 5.0) -> None:
        """关闭池内所有会话；可重复调用，之后仍可重新创建会话。"""
        entries: list[_Entry]
        workers: list[asyncio.Task[None]]
        async with self._state_lock:
            entries = list(self._entries.values())
            for entry in entries:
                entry.dead = True
                self._detach_entry_locked(entry)
            self._buckets.clear()
            self._pending_by_key.clear()
            workers = list(self._workers)
            self._wakeup_event().set()

        for entry in entries:
            await self._shutdown_worker(entry, force=False)

        # 正在初始化、还没进入 _entries 的条目：直接取消。
        current = asyncio.current_task()
        leftovers = [worker for worker in workers if worker is not current]
        for worker in leftovers:
            worker.cancel()
        if leftovers:
            await asyncio.gather(*leftovers, return_exceptions=True)
        self._workers.clear()

    # ---------- 池逻辑（全部在事件循环内） ----------

    def _wakeup_event(self) -> asyncio.Event:
        if self._wakeup is None:
            self._wakeup = asyncio.Event()
        return self._wakeup

    async def _run_direct(
        self,
        url: str,
        token: str | None,
        operation: Operation,
        timeout: float,
    ) -> Any:
        """回滚开关：MCP_POOL_MAX_SESSIONS=0 时每次新建，与旧行为一致。"""
        async with self._connector(url, token, timeout) as session:
            await session.initialize()
            return await operation(session)

    async def _acquire(
        self,
        url: str,
        token: str | None,
        token_digest: str,
        timeout: float,
    ) -> _Entry:
        key = (url, token_digest)
        wakeup = self._wakeup_event()
        acquire_timeout = self.config.acquire_timeout
        deadline = (
            asyncio.get_running_loop().time() + acquire_timeout if acquire_timeout > 0 else None
        )
        while True:
            expired: list[_Entry]
            async with self._state_lock:
                expired = self._collect_expired_locked()
            if expired:
                for entry in expired:
                    await self._shutdown_worker(entry, force=False)
                continue

            create = False
            victim: _Entry | None = None
            async with self._state_lock:
                reused = await self._try_reuse_locked(key)
                if reused is not None:
                    return reused

                if self._bucket_count(key) < self.config.max_per_token:
                    if self._has_room():
                        self._pending_by_key[key] = self._pending_by_key.get(key, 0) + 1
                        self._creating += 1
                        create = True
                    else:
                        victim = self._pick_lru_victim_locked()
                        if victim is not None:
                            self._detach_entry_locked(victim)
                            self._stats.evictions += 1

            if create:
                try:
                    entry = await self._create_entry(url, token, token_digest, timeout)
                except BaseException:
                    async with self._state_lock:
                        self._release_reservation_locked(key)
                    wakeup.set()
                    raise

                close_entry: _Entry | None = None
                async with self._state_lock:
                    self._release_reservation_locked(key)
                    if entry.dead:
                        close_entry = entry
                    else:
                        self._entries[entry.seq] = entry
                        self._buckets.setdefault(key, []).append(entry)
                        self._stats.created += 1
                        self._stats.misses += 1
                        await entry.lock.acquire()
                        entry.last_used = self._clock()
                    wakeup.set()

                if close_entry is not None:
                    await self._shutdown_worker(close_entry, force=True)
                    continue
                return entry

            if victim is not None:
                await self._shutdown_worker(victim, force=False)
                wakeup.set()
                continue

            wakeup.clear()
            if deadline is None:
                await wakeup.wait()
                continue
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise McpPoolBusy(f"MCP 会话池繁忙：等待可用会话超过 {acquire_timeout:g}s")
            try:
                await asyncio.wait_for(wakeup.wait(), remaining)
            except TimeoutError:
                raise McpPoolBusy(
                    f"MCP 会话池繁忙：等待可用会话超过 {acquire_timeout:g}s"
                ) from None

    async def _try_reuse_locked(self, key: tuple[str, str]) -> _Entry | None:
        for entry in list(self._buckets.get(key, ())):
            if entry.dead or entry.lock.locked():
                continue
            # 锁未占用时 acquire 不会让出事件循环，因此在池锁内是安全的。
            await entry.lock.acquire()
            if entry.dead:  # 条目在等待期间被回收
                entry.lock.release()
                continue
            entry.last_used = self._clock()
            self._stats.hits += 1
            return entry
        return None

    def _bucket_count(self, key: tuple[str, str]) -> int:
        return len(self._buckets.get(key, ())) + self._pending_by_key.get(key, 0)

    def _has_room(self) -> bool:
        return len(self._entries) + self._creating < self.config.max_sessions

    def _pick_lru_victim_locked(self) -> _Entry | None:
        candidates = [
            entry for entry in self._entries.values() if not entry.dead and not entry.lock.locked()
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda entry: entry.last_used)

    def _detach_entry_locked(self, entry: _Entry) -> None:
        self._entries.pop(entry.seq, None)
        bucket = self._buckets.get(entry.key)
        if bucket is not None:
            try:
                bucket.remove(entry)
            except ValueError:  # pragma: no cover - 防御性
                pass
            if not bucket:
                del self._buckets[entry.key]

    def _release_reservation_locked(self, key: tuple[str, str]) -> None:
        if self._creating > 0:
            self._creating -= 1
        remaining = self._pending_by_key.get(key, 0) - 1
        if remaining <= 0:
            self._pending_by_key.pop(key, None)
        else:
            self._pending_by_key[key] = remaining

    async def _create_entry(
        self,
        url: str,
        token: str | None,
        token_digest: str,
        timeout: float,
    ) -> _Entry:
        async with self._state_lock:
            self._seq += 1
            seq = self._seq
            entry = _Entry(seq, url, token_digest, timeout, self._clock())
            worker = asyncio.create_task(
                self._entry_worker(entry, token), name=f"mcp-pool-session-{seq}"
            )
            entry.worker = worker
            self._workers.add(worker)

        try:
            # shield：调用方被取消时不把 ready 一起取消，worker 的异常仍可读取。
            await asyncio.shield(entry.ready)
        except BaseException:
            entry.dead = True
            await self._shutdown_worker(entry, force=True)
            raise
        return entry

    async def _entry_worker(self, entry: _Entry, token: str | None) -> None:
        task = asyncio.current_task()
        try:
            async with self._connector(entry.url, token, entry.timeout) as session:
                token = None  # 不把凭据留在常驻 worker 的局部变量里
                await session.initialize()
                entry.session = session
                if not entry.ready.done():
                    entry.ready.set_result(None)

                while True:
                    command = await entry.queue.get()
                    if command is _CLOSE:
                        return
                    request = command
                    future: asyncio.Future[Any] = request.future
                    if future.cancelled():
                        continue
                    try:
                        result = await request.operation(session)
                    except asyncio.CancelledError:
                        if entry.closing:
                            # 池主动关闭/回收该条目：这是取消，不是调用失败。
                            if not future.done():
                                future.cancel()
                        elif not future.done():
                            # 传输层任务组被取消（例如服务端断开连接）时 SDK 会抛
                            # CancelledError，而 worker 并没有收到池的关闭指令。
                            # 转成 OSError 子类，客户端会归类为 network。
                            future.set_exception(ConnectionError("MCP 会话在调用过程中被中断"))
                        raise
                    except BaseException as exc:
                        if not future.done():
                            future.set_exception(exc)
                    else:
                        if not future.done():
                            future.set_result(result)
        except BaseException as exc:
            if not entry.ready.done():
                entry.ready.set_exception(exc)
            else:
                logger.debug("mcp pool: 会话 worker 提前结束", exc_info=True)
        finally:
            entry.session = None
            if task is not None:
                self._workers.discard(task)

    async def _execute(self, entry: _Entry, operation: Operation) -> Any:
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        entry.queue.put_nowait(_Request(operation, future))
        return await future

    def _collect_expired_locked(self) -> list[_Entry]:
        if not self._entries:
            return []
        now = self._clock()
        expired = [
            entry
            for entry in self._entries.values()
            if not entry.dead
            and not entry.lock.locked()
            and now - entry.last_used > self.config.idle_seconds
        ]
        for entry in expired:
            entry.dead = True
            self._detach_entry_locked(entry)
            self._stats.evictions += 1
        if expired:
            self._wakeup_event().set()
        return expired

    async def _evict(self, entry: _Entry, *, force: bool = False) -> None:
        async with self._state_lock:
            if entry.dead:
                return
            entry.dead = True
            self._detach_entry_locked(entry)
            self._stats.evictions += 1
            self._wakeup_event().set()
        logger.debug(
            "mcp pool: 回收会话 host=%s 当前会话数=%s",
            _url_label(entry.url),
            len(self._entries),
        )
        await self._shutdown_worker(entry, force=force)

    async def _shutdown_worker(self, entry: _Entry, *, force: bool) -> None:
        worker = entry.worker
        if worker is None or worker.done():
            if worker is not None:
                try:
                    await worker
                except BaseException:
                    pass
            return

        if not force:
            entry.queue.put_nowait(_CLOSE)
            try:
                await asyncio.wait_for(asyncio.shield(worker), _CLOSE_TIMEOUT)
                return
            except TimeoutError:
                pass
            except asyncio.CancelledError:
                entry.closing = True
                worker.cancel()
                raise

        entry.closing = True
        worker.cancel()
        try:
            await worker
        except BaseException:
            pass


def get_pool() -> McpConnectionPool:
    """返回当前事件循环的默认池。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        raise RuntimeError("get_pool() 需要在事件循环内调用") from None
    with _default_pools_lock:
        pool = _default_pools.get(loop)
        if pool is None:
            pool = McpConnectionPool()
            _default_pools[loop] = pool
    return pool
