"""Tool Bridge 进程内的 MCP 会话池。

Tool Bridge 的视图是同步的，而 MCP SDK 是异步的。这里维护一个后台事件循环线程，
同步调用通过 ``run_coroutine_threadsafe`` 提交；同一个 ``(MCP URL, token 哈希)``
只建立并初始化一次 ``ClientSession``，后续调用复用它。

几个关键约束：

* 池只在后台事件循环内读写，跨线程只做提交/等待，因此不需要跨线程锁。
* MCP SDK 的 ``streamable_http_client`` 与 ``ClientSession`` 内部使用 anyio 任务组，
  进入和退出必须在同一个 asyncio Task 里。每个条目因此有一个常驻 worker Task：
  由它进入/退出连接上下文，其他协程只把请求排进队列。
* token 只以 sha256 哈希作为键；日志只记 URL 主机，不记 token 或哈希。
"""

from __future__ import annotations

import asyncio
import atexit
import hashlib
import logging
import os
import threading
import time
import weakref
from collections.abc import Awaitable, Callable, Coroutine, Mapping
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

# 无 token 时使用的固定池键（只用于允许匿名的调用）。
_ANONYMOUS = "anonymous"
# 关闭条目时等待 worker 自然收尾的时长；超时后强制取消。
_CLOSE_TIMEOUT = 2.0
# 提交给事件循环的总等待时间 = MCP 调用超时 + 这个余量。
_SUBMIT_GRACE = 5.0

_CLOSE = object()

# 连接的建立方式。默认实现是 Streamable HTTP；测试可以注入假的 connector。
# connector 只负责传输与 ClientSession，initialize 由池统一执行。
Connector = Callable[[str, str | None, float], AbstractAsyncContextManager[ClientSession]]
Operation = Callable[[ClientSession], Awaitable[Any]]


@dataclass(frozen=True)
class PoolConfig:
    """池配置；环境变量在首次创建池时读取。"""

    max_sessions: int = DEFAULT_MAX_SESSIONS
    idle_seconds: float = DEFAULT_IDLE_SECONDS
    max_per_token: int = DEFAULT_MAX_PER_TOKEN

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
        )


def _read_int(source: Mapping[str, str], name: str, default: int, *, minimum: int) -> int:
    raw = source.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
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
    except (TypeError, ValueError):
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
async def streamable_http_connection(url: str, token: str | None, timeout: float) -> Any:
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
    """一个已建立（或正在建立）的 MCP 会话。只在池的事件循环内访问。"""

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


_pools: weakref.WeakSet[McpConnectionPool] = weakref.WeakSet()
_pools_lock = threading.Lock()
_default_pool: McpConnectionPool | None = None
_default_pool_lock = threading.Lock()


class McpConnectionPool:
    """进程内、按 worker 隔离的 MCP 会话池。"""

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
        self._start_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

        # 以下状态只在后台事件循环线程内访问。
        self._entries: dict[int, _Entry] = {}
        self._buckets: dict[tuple[str, str], list[_Entry]] = {}
        self._pending_by_key: dict[tuple[str, str], int] = {}
        self._creating = 0
        self._workers: set[asyncio.Task[None]] = set()
        self._wakeup: asyncio.Event | None = None
        self._seq = 0
        self._stats = PoolStats()

        with _pools_lock:
            _pools.add(self)

    # ---------- 对外同步接口 ----------

    def run(
        self,
        url: str,
        token: str | None,
        operation: Operation,
        timeout: float = 10.0,
    ) -> Any:
        """在池里执行一次操作；由 McpClient 的同步方法调用。"""
        return self._submit(self._run_entry(url, token, operation, timeout), timeout)

    def snapshot(self) -> dict[str, int]:
        """返回池计数快照（只含数值，不含 token）。"""
        return {
            "entries": len(self._entries),
            "max_sessions": self.config.max_sessions,
            "created": self._stats.created,
            "hits": self._stats.hits,
            "misses": self._stats.misses,
            "evictions": self._stats.evictions,
            "errors": self._stats.errors,
        }

    def close_all(self, timeout: float = 5.0) -> None:
        """关闭池内所有会话并停止后台事件循环。可重复调用。"""
        with self._start_lock:
            loop = self._loop
            thread = self._thread
            self._loop = None
            self._thread = None
        if loop is None:
            return
        if loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self._close_all_async(), loop).result(timeout)
            except Exception:  # pragma: no cover - 退出路径只记日志
                logger.warning("mcp pool: close_all 未完成后台清理", exc_info=True)
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)

    # ---------- 事件循环线程 ----------

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._start_lock:
            thread = self._thread
            if thread is not None and thread.is_alive() and self._loop is not None:
                return self._loop

            loop = asyncio.new_event_loop()
            ready = threading.Event()

            def run_loop() -> None:
                asyncio.set_event_loop(loop)
                ready.set()
                try:
                    loop.run_forever()
                finally:
                    pending = asyncio.all_tasks(loop)
                    for task in pending:
                        task.cancel()
                    if pending:  # pragma: no branch - 正常退出时通常为空
                        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    loop.close()

            # 新循环意味着旧循环上的状态全部失效。
            self._entries.clear()
            self._buckets.clear()
            self._pending_by_key.clear()
            self._creating = 0
            self._workers.clear()
            self._wakeup = None
            self._loop = loop
            thread = threading.Thread(target=run_loop, name="mcp-pool", daemon=True)
            self._thread = thread
            thread.start()
            ready.wait()
            return loop

    def _submit(self, coro: Coroutine[Any, Any, Any], timeout: float) -> Any:
        loop = self._ensure_loop()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout + _SUBMIT_GRACE)
        except TimeoutError:
            future.cancel()
            raise

    def _loop_state(self) -> asyncio.Event:
        if self._wakeup is None:
            self._wakeup = asyncio.Event()
        return self._wakeup

    # ---------- 池逻辑（全部在后台事件循环内） ----------

    async def _run_entry(
        self,
        url: str,
        token: str | None,
        operation: Operation,
        timeout: float,
    ) -> Any:
        wakeup = self._loop_state()
        token_digest = token_hash(token)

        if self.config.max_sessions == 0:
            return await self._run_direct(url, token, operation, timeout)

        entry = await self._acquire(url, token, token_digest, timeout)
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
            entry.last_used = self._clock()
            if entry.lock.locked():
                entry.lock.release()
            wakeup.set()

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
        wakeup = self._loop_state()
        while True:
            wakeup.clear()
            await self._sweep_expired()

            for entry in list(self._buckets.get(key, ())):
                if entry.dead or entry.lock.locked():
                    continue
                await entry.lock.acquire()
                if entry.dead:  # 条目在等待期间被回收
                    entry.lock.release()
                    continue
                entry.last_used = self._clock()
                self._stats.hits += 1
                return entry

            if self._bucket_count(key) < self.config.max_per_token:
                if not self._has_room():
                    victim = self._pick_lru_victim()
                    if victim is not None:
                        await self._evict(victim)
                        continue
                else:
                    entry = await self._create_reserved_entry(url, token, token_digest, timeout)
                    self._buckets.setdefault(key, []).append(entry)
                    await entry.lock.acquire()
                    entry.last_used = self._clock()
                    self._stats.misses += 1
                    return entry

            await wakeup.wait()

    def _bucket_count(self, key: tuple[str, str]) -> int:
        return len(self._buckets.get(key, ())) + self._pending_by_key.get(key, 0)

    def _has_room(self) -> bool:
        return len(self._entries) + self._creating < self.config.max_sessions

    def _pick_lru_victim(self) -> _Entry | None:
        candidates = [
            entry for entry in self._entries.values() if not entry.dead and not entry.lock.locked()
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda entry: entry.last_used)

    async def _create_reserved_entry(
        self,
        url: str,
        token: str | None,
        token_digest: str,
        timeout: float,
    ) -> _Entry:
        key = (url, token_digest)
        self._pending_by_key[key] = self._pending_by_key.get(key, 0) + 1
        self._creating += 1
        try:
            return await self._create_entry(url, token, token_digest, timeout)
        except BaseException:
            self._loop_state().set()  # 让同 key 的等待者重试
            raise
        finally:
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
        self._seq += 1
        entry = _Entry(self._seq, url, token_digest, timeout, self._clock())
        worker = asyncio.create_task(
            self._entry_worker(entry, token), name=f"mcp-pool-session-{entry.seq}"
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
        self._entries[entry.seq] = entry
        self._stats.created += 1
        logger.debug(
            "mcp pool: 新建会话 host=%s 当前会话数=%s",
            _url_label(url),
            len(self._entries),
        )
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

    async def _sweep_expired(self) -> None:
        if not self._entries:
            return
        now = self._clock()
        expired = [
            entry
            for entry in self._entries.values()
            if not entry.dead
            and not entry.lock.locked()
            and now - entry.last_used > self.config.idle_seconds
        ]
        for entry in expired:
            await self._evict(entry)

    async def _evict(self, entry: _Entry, *, force: bool = False) -> None:
        if entry.dead:
            return
        entry.dead = True
        self._entries.pop(entry.seq, None)
        bucket = self._buckets.get(entry.key)
        if bucket is not None:
            try:
                bucket.remove(entry)
            except ValueError:  # pragma: no cover - 防御性
                pass
            if not bucket:
                del self._buckets[entry.key]
        self._stats.evictions += 1
        if self._wakeup is not None:
            self._wakeup.set()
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

    async def _close_all_async(self) -> None:
        wakeup = self._loop_state()
        for entry in list(self._entries.values()):
            entry.dead = True
            self._entries.pop(entry.seq, None)
            await self._shutdown_worker(entry, force=False)
        self._buckets.clear()
        self._pending_by_key.clear()
        leftovers = list(self._workers)  # 正在初始化、还没进入 _entries 的条目
        for worker in leftovers:
            worker.cancel()
        if leftovers:
            await asyncio.gather(*leftovers, return_exceptions=True)
        self._workers.clear()
        wakeup.set()


def get_pool() -> McpConnectionPool:
    """返回进程内默认池（每个 worker 一个）。"""
    global _default_pool
    if _default_pool is None:
        with _default_pool_lock:
            if _default_pool is None:
                _default_pool = McpConnectionPool()
    return _default_pool


def _close_registered_pools() -> None:
    with _pools_lock:
        pools = list(_pools)
    for pool in pools:
        try:
            pool.close_all()
        except Exception:  # pragma: no cover - 解释器退出路径
            pass


atexit.register(_close_registered_pools)
