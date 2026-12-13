"""Tool Bridge 原生异步 MCP 会话池测试。

用一个最小化的 Streamable HTTP 假服务统计 initialize / 连接 / 并发，
覆盖复用、token 隔离、TTL/LRU、错误回收重建、串行化、关闭、凭据隐私，
并确认池不再启动后台事件循环线程。
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx2
import pytest
from mcp.shared.exceptions import MCPError
from tool_bridge.client import McpCallError, McpClient
from tool_bridge.pool import McpConnectionPool, PoolConfig


class FakeMcpServer:
    """最小 Streamable HTTP MCP 服务：JSON 响应，不启用 session id。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.initialize_count = 0
        self.method_counts: dict[str, int] = {}
        self.auth_headers: list[str] = []
        self.active_by_token: dict[str, int] = {}
        self.max_active_by_token: dict[str, int] = {}
        self.active_total = 0
        self.max_active_total = 0
        self.delay = 0.0
        # token -> "auth" / "protocol" / "network"；只影响 tools/call，initialize 仍成功。
        self.fail_mode: dict[str, str] = {}

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeMcpHandler)
        self._httpd.daemon_threads = True
        self._httpd.fake = self  # type: ignore[attr-defined]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}/mcp"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(5)

    def method_count(self, method: str) -> int:
        with self.lock:
            return self.method_counts.get(method, 0)


class _FakeMcpHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):  # noqa: ARG002 - 静默
        pass

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
        fake: FakeMcpServer = self.server.fake  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            message = json.loads(raw or b"{}")
        except ValueError:
            self.send_error(400)
            return

        method = message.get("method")
        auth = self.headers.get("Authorization", "")
        token = auth[len("Bearer ") :] if auth.startswith("Bearer ") else ""

        with fake.lock:
            fake.auth_headers.append(auth)
            if method == "initialize":
                fake.initialize_count += 1
            if method:
                fake.method_counts[method] = fake.method_counts.get(method, 0) + 1
            fake.active_by_token[token] = fake.active_by_token.get(token, 0) + 1
            fake.max_active_by_token[token] = max(
                fake.max_active_by_token.get(token, 0), fake.active_by_token[token]
            )
            fake.active_total += 1
            fake.max_active_total = max(fake.max_active_total, fake.active_total)

        try:
            if fake.delay and method == "tools/call":
                time.sleep(fake.delay)
            self._dispatch(fake, message, token)
        finally:
            with fake.lock:
                fake.active_by_token[token] -= 1
                fake.active_total -= 1

    def _dispatch(self, fake: FakeMcpServer, message: dict, token: str) -> None:
        method = message.get("method")
        if method == "initialize":
            params = message.get("params") or {}
            self._send_json(
                _result(
                    message,
                    {
                        "protocolVersion": params.get("protocolVersion", "2025-11-25"),
                        "capabilities": {},
                        "serverInfo": {"name": "fake-mcp", "version": "1.0"},
                    },
                )
            )
        elif method == "notifications/initialized":
            self._send_status(202)
        elif method == "tools/list":
            self._send_json(
                _result(
                    message,
                    {
                        "tools": [
                            {
                                "name": "echo",
                                "description": "Echo text",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"text": {"type": "string"}},
                                },
                            }
                        ]
                    },
                )
            )
        elif method == "tools/call":
            mode = fake.fail_mode.get(token)
            if mode == "auth":
                self._send_json(_error(message, -32001, "unauthorized"))
            elif mode == "protocol":
                self._send_json(_error(message, -32601, "method not found"))
            elif mode == "network":
                # 不写响应直接断开，客户端表现为传输/网络错误。
                self.close_connection = True
            else:
                arguments = (message.get("params") or {}).get("arguments") or {}
                text = str(arguments.get("text", "ok"))
                self._send_json(
                    _result(
                        message,
                        {"content": [{"type": "text", "text": text}], "isError": False},
                    )
                )
        elif method == "ping":
            self._send_json(_result(message, {}))
        else:
            self._send_json(_error(message, -32601, f"unknown method {method}"))

    def _send_json(self, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_status(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()


def _result(message: dict, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": message.get("id"), "result": result}


def _error(message: dict, code: int, text: str) -> dict:
    return {"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": code, "message": text}}


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.value = start

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


@pytest.fixture
def server():
    fake = FakeMcpServer()
    yield fake
    fake.close()


def _pool(**overrides) -> McpConnectionPool:
    config = PoolConfig(
        max_sessions=overrides.pop("max_sessions", 10),
        idle_seconds=overrides.pop("idle_seconds", 300.0),
        max_per_token=overrides.pop("max_per_token", 1),
        acquire_timeout=overrides.pop("acquire_timeout", 10.0),
    )
    return McpConnectionPool(config, **overrides)


@pytest.fixture
async def pool():
    p = _pool()
    try:
        yield p
    finally:
        await p.close_all()


def _client(server: FakeMcpServer, pool: McpConnectionPool) -> McpClient:
    return McpClient(server.url, timeout=5.0, pool=pool)


# ---------- 配置 ----------


def test_config_defaults():
    config = PoolConfig.from_env({})
    assert (
        config.max_sessions,
        config.idle_seconds,
        config.max_per_token,
        config.acquire_timeout,
    ) == (100, 300.0, 1, 10.0)


def test_config_reads_valid_values():
    config = PoolConfig.from_env(
        {
            "MCP_POOL_MAX_SESSIONS": "7",
            "MCP_POOL_IDLE_SECONDS": "12.5",
            "MCP_POOL_MAX_PER_TOKEN": "3",
            "MCP_POOL_ACQUIRE_TIMEOUT": "2.5",
        }
    )
    assert (
        config.max_sessions,
        config.idle_seconds,
        config.max_per_token,
        config.acquire_timeout,
    ) == (7, 12.5, 3, 2.5)


def test_config_zero_max_sessions_disables_reuse():
    assert PoolConfig.from_env({"MCP_POOL_MAX_SESSIONS": "0"}).max_sessions == 0


def test_config_invalid_values_fall_back_with_warning(monkeypatch):
    # 不用 caplog：全量测试里其他用例可能改动全局 logging 状态；直接断言
    # PoolConfig 调用了 logger.warning，行为本身仍被覆盖。
    from tool_bridge import pool as pool_module

    warnings: list[str] = []

    def capture_warning(message, *args, **kwargs):
        warnings.append(message % args if args else message)

    monkeypatch.setattr(pool_module.logger, "warning", capture_warning)
    config = PoolConfig.from_env(
        {
            "MCP_POOL_MAX_SESSIONS": "not-a-number",
            "MCP_POOL_IDLE_SECONDS": "-1",
            "MCP_POOL_MAX_PER_TOKEN": "0",
            "MCP_POOL_ACQUIRE_TIMEOUT": "-1",
        }
    )
    assert (
        config.max_sessions,
        config.idle_seconds,
        config.max_per_token,
        config.acquire_timeout,
    ) == (100, 300.0, 1, 10.0)
    text = "\n".join(warnings)
    assert "MCP_POOL_MAX_SESSIONS" in text
    assert "MCP_POOL_IDLE_SECONDS" in text
    assert "MCP_POOL_MAX_PER_TOKEN" in text
    assert "MCP_POOL_ACQUIRE_TIMEOUT" in text


# ---------- 复用与隔离 ----------


async def test_two_calls_reuse_one_initialized_session(server, pool):
    client = _client(server, pool)

    first = await client.acall_tool("echo", {"text": "one"}, "token-a")
    second = await client.acall_tool("echo", {"text": "two"}, "token-a")

    assert (first.text, second.text) == ("one", "two")
    assert server.initialize_count == 1
    assert server.method_count("tools/call") == 2
    assert pool.snapshot()["entries"] == 1


async def test_list_tools_reuses_session(server, pool):
    client = _client(server, pool)
    assert [t.name for t in await client.alist_tools("token-a")] == ["echo"]
    assert [t.name for t in await client.alist_tools("token-a")] == ["echo"]
    assert server.initialize_count == 1


async def test_different_tokens_get_separate_sessions(server, pool):
    client = _client(server, pool)

    await client.acall_tool("echo", {"text": "a"}, "token-a")
    await client.acall_tool("echo", {"text": "b"}, "token-b")

    assert server.initialize_count == 2
    assert "Bearer token-a" in server.auth_headers
    assert "Bearer token-b" in server.auth_headers
    assert pool.snapshot()["entries"] == 2


async def test_max_sessions_zero_creates_new_session_each_call(server):
    p = _pool(max_sessions=0)
    try:
        client = _client(server, p)
        await client.acall_tool("echo", {"text": "a"}, "token-a")
        await client.acall_tool("echo", {"text": "b"}, "token-a")
        assert server.initialize_count == 2
        assert p.snapshot()["entries"] == 0
    finally:
        await p.close_all()


# ---------- TTL / LRU ----------


async def test_idle_ttl_evicts_and_rebuilds(server):
    clock = FakeClock()
    p = _pool(idle_seconds=10, clock=clock)
    try:
        client = _client(server, p)
        await client.acall_tool("echo", {"text": "a"}, "token-a")
        assert server.initialize_count == 1

        clock.advance(11)
        await client.acall_tool("echo", {"text": "b"}, "token-a")

        assert server.initialize_count == 2
        assert p.snapshot()["entries"] == 1
    finally:
        await p.close_all()


async def test_lru_evicts_oldest_when_capacity_reached(server):
    clock = FakeClock()
    p = _pool(max_sessions=2, clock=clock)
    try:
        client = _client(server, p)

        await client.acall_tool("echo", {"text": "a"}, "token-a")  # t=1000
        clock.advance(1)
        await client.acall_tool("echo", {"text": "b"}, "token-b")  # t=1001
        assert server.initialize_count == 2
        assert p.snapshot()["entries"] == 2

        clock.advance(1)
        await client.acall_tool("echo", {"text": "c"}, "token-c")  # 回收最久未使用的 token-a
        assert server.initialize_count == 3
        assert p.snapshot()["entries"] == 2

        # token-b 仍在池里，复用不新建
        await client.acall_tool("echo", {"text": "b2"}, "token-b")
        assert server.initialize_count == 3

        # token-a 已被回收，需要重建
        await client.acall_tool("echo", {"text": "a2"}, "token-a")
        assert server.initialize_count == 4
    finally:
        await p.close_all()


# ---------- 错误回收重建 ----------


async def test_auth_error_evicts_and_rebuilds_next_call(server, pool):
    server.fail_mode["bad-token"] = "auth"
    client = _client(server, pool)

    for _ in range(2):
        with pytest.raises(McpCallError) as info:
            await client.acall_tool("echo", {"text": "x"}, "bad-token")
        assert info.value.kind == "auth"
        assert pool.snapshot()["entries"] == 0

    assert server.initialize_count == 2  # 每次失败后都会重建
    assert server.method_count("tools/call") == 2  # 不自动重试


async def test_protocol_error_evicts_and_rebuilds(server, pool):
    server.fail_mode["proto-token"] = "protocol"
    client = _client(server, pool)

    with pytest.raises(McpCallError) as info:
        await client.acall_tool("echo", {"text": "x"}, "proto-token")
    assert info.value.kind == "protocol"
    assert pool.snapshot()["entries"] == 0

    with pytest.raises(McpCallError):
        await client.acall_tool("echo", {"text": "x"}, "proto-token")
    assert server.initialize_count == 2
    assert server.method_count("tools/call") == 2


async def test_network_error_evicts_and_rebuilds(server, pool):
    server.fail_mode["net-token"] = "network"
    client = _client(server, pool)

    with pytest.raises(McpCallError) as info:
        await client.acall_tool("echo", {"text": "x"}, "net-token")
    # 连接被断开应归到 network（SDK 可能包一层 ExceptionGroup，客户端会解包）。
    assert info.value.kind == "network"
    assert pool.snapshot()["entries"] == 0

    with pytest.raises(McpCallError):
        await client.acall_tool("echo", {"text": "x"}, "net-token")
    assert server.initialize_count == 2
    assert server.method_count("tools/call") == 2


async def test_auth_error_on_reused_session_evicts_and_rebuilds(server, pool):
    client = _client(server, pool)

    await client.acall_tool("echo", {"text": "ok"}, "flip")
    assert server.initialize_count == 1

    server.fail_mode["flip"] = "auth"
    with pytest.raises(McpCallError) as info:
        await client.acall_tool("echo", {"text": "no"}, "flip")
    assert info.value.kind == "auth"
    # 第二次调用复用了已有会话（没有重新 initialize），随后该会话被回收。
    assert server.initialize_count == 1
    assert pool.snapshot()["entries"] == 0

    del server.fail_mode["flip"]
    await client.acall_tool("echo", {"text": "again"}, "flip")
    assert server.initialize_count == 2


async def test_operation_error_evicts_only_that_token(server, pool):
    server.fail_mode["bad"] = "protocol"
    client = _client(server, pool)

    await client.acall_tool("echo", {"text": "good"}, "good-token")
    with pytest.raises(McpCallError):
        await client.acall_tool("echo", {"text": "bad"}, "bad")
    # 另一个 token 的会话不受影响
    await client.acall_tool("echo", {"text": "good2"}, "good-token")
    assert server.initialize_count == 2


# ---------- 并发 ----------


async def test_same_token_calls_are_serialized(server, pool):
    server.delay = 0.15
    client = _client(server, pool)

    results = await asyncio.gather(
        client.acall_tool("echo", {"text": "v0"}, "same-token"),
        client.acall_tool("echo", {"text": "v1"}, "same-token"),
    )

    assert sorted(result.text for result in results) == ["v0", "v1"]
    assert server.max_active_by_token["same-token"] == 1
    assert server.initialize_count == 1


async def test_different_tokens_run_in_parallel(server, pool):
    server.delay = 0.25
    client = _client(server, pool)

    await asyncio.gather(
        client.acall_tool("echo", {"text": "v0"}, "token-0"),
        client.acall_tool("echo", {"text": "v1"}, "token-1"),
    )

    # 两个请求同时在服务端处于活跃状态，而不是一前一后。
    assert server.max_active_total >= 2
    assert server.initialize_count == 2


async def test_per_token_limit_queues_extra_calls(server):
    server.delay = 0.2
    p = _pool(max_per_token=2)
    try:
        client = _client(server, p)
        results = await asyncio.gather(
            client.acall_tool("echo", {"text": "v0"}, "same"),
            client.acall_tool("echo", {"text": "v1"}, "same"),
            client.acall_tool("echo", {"text": "v2"}, "same"),
        )

        assert sorted(result.text for result in results) == ["v0", "v1", "v2"]
        assert server.initialize_count == 2  # 上限 2，不会为第 3 个调用新建
        assert p.snapshot()["entries"] == 2
        assert server.max_active_by_token["same"] <= 2
    finally:
        await p.close_all()


async def test_acquire_timeout_returns_busy(server):
    server.delay = 0.5
    p = _pool(max_sessions=1, max_per_token=1, acquire_timeout=0.05)
    try:
        client = _client(server, p)
        first = asyncio.create_task(client.acall_tool("echo", {"text": "a"}, "token-a"))
        await asyncio.sleep(0.1)  # 让第一个调用占用唯一会话
        with pytest.raises(McpCallError) as err:
            await client.acall_tool("echo", {"text": "b"}, "token-b")
        assert err.value.kind == "busy"
        assert "繁忙" in str(err.value)
        await first
        assert p.snapshot()["entries"] == 1
    finally:
        await p.close_all()


def test_busy_error_maps_to_503():
    from tool_bridge.app import _mcp_http_error

    exc = _mcp_http_error(McpCallError("busy", "pool busy"))
    assert exc.status_code == 503
    assert exc.detail["code"] == "mcp_pool_busy"


# ---------- 关闭与凭据 ----------


async def test_close_all_closes_sessions_and_allows_restart(server, pool):
    client = _client(server, pool)
    await client.acall_tool("echo", {"text": "a"}, "token-a")
    assert pool.snapshot()["entries"] == 1

    await pool.close_all()
    assert pool.snapshot()["entries"] == 0

    await client.acall_tool("echo", {"text": "b"}, "token-a")
    assert server.initialize_count == 2


async def test_token_never_appears_in_logs(server, pool, caplog):
    secret = "super-secret-token-value-123"
    client = _client(server, pool)
    with caplog.at_level(logging.DEBUG):
        await client.acall_tool("echo", {"text": "a"}, secret)
    assert secret not in caplog.text
    assert secret not in str(pool.snapshot())


async def test_pool_does_not_create_background_loop_thread(server):
    p = _pool()
    try:
        client = _client(server, p)
        await client.acall_tool("echo", {"text": "x"}, "token-a")
        # 旧实现持有 _thread/_loop 并在名为 mcp-pool 的后台线程里跑事件循环；
        # 会话 worker 现在是普通 asyncio Task，不会新增线程。
        assert not hasattr(p, "_thread")
        assert not hasattr(p, "_loop")
        assert not any(thread.name == "mcp-pool" for thread in threading.enumerate())
    finally:
        await p.close_all()


# ---------- 池级错误分类（不依赖 HTTP 传输细节） ----------


class _BrokenSession:
    async def initialize(self) -> None:
        return None

    async def call_tool(self, name, arguments=None):
        raise httpx2.ConnectError("connection refused")


class _BrokenConnector:
    async def __aenter__(self):
        return _BrokenSession()

    async def __aexit__(self, *exc_info):
        return None


async def test_network_error_from_connector_is_classified_and_evicted():
    p = McpConnectionPool(PoolConfig(), connector=lambda *_: _BrokenConnector())
    try:
        client = McpClient("http://fake/mcp", timeout=5.0, pool=p)
        with pytest.raises(McpCallError) as info:
            await client.acall_tool("echo", {}, "token")
        assert info.value.kind == "network"
        assert p.snapshot()["entries"] == 0
    finally:
        await p.close_all()


async def test_mcp_error_is_still_mapped_to_auth():
    class _AuthSession:
        async def initialize(self) -> None:
            return None

        async def call_tool(self, name, arguments=None):
            raise MCPError(code=-32001, message="no")

    class _AuthConnector:
        async def __aenter__(self):
            return _AuthSession()

        async def __aexit__(self, *exc_info):
            return None

    p = McpConnectionPool(PoolConfig(), connector=lambda *_: _AuthConnector())
    try:
        client = McpClient("http://fake/mcp", timeout=5.0, pool=p)
        with pytest.raises(McpCallError) as info:
            await client.acall_tool("echo", {}, "token")
        assert info.value.kind == "auth"
    finally:
        await p.close_all()
