"""MCP 客户端封装：基于官方 SDK，把异步调用包成同步方法，并把异常归类。"""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
from mcp.client import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError as McpError

# 与服务端约定：未通过认证时返回的 JSON-RPC 错误码
UNAUTHORIZED = -32001


class McpCallError(Exception):
    """调用 MCP 服务失败。

    kind:
      - "auth"      未携带令牌、令牌无效或已过期
      - "network"   连不上 MCP 服务
      - "protocol"  MCP 服务返回了协议错误
    """

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass
class ToolResult:
    text: str  # 工具返回的文本
    is_error: bool  # True 表示工具执行失败，text 里是失败原因
    data: Any  # text 能解析成 JSON 时为解析结果，否则为 None


@dataclass
class ToolInfo:
    name: str
    description: str
    input_schema: dict


def _unwrap(exc: BaseException) -> BaseException:
    """SDK 用任务组跑请求，错误外面常包着一层或多层 ExceptionGroup，这里取出最里面的那个。"""
    while isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
        exc = exc.exceptions[0]
    return exc


class McpClient:
    def __init__(self, url: str, timeout: float = 10.0):
        self.url = url
        self.timeout = timeout

    @asynccontextmanager
    async def _session(self, token: str | None):
        headers = {"Accept": "application/json, text/event-stream"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            # trust_env=False：MCP 端点始终是内部服务，不能继承开发者 shell/系统里的
            # HTTP(S)_PROXY / ALL_PROXY。否则 127.0.0.1 会被代理转发，代理连不到本机
            # MCP 服务时返回 502，表现为"工具服务返回异常状态（HTTP 502）"。
            async with httpx2.AsyncClient(
                headers=headers, timeout=self.timeout, trust_env=False
            ) as http:
                async with streamable_http_client(self.url, http_client=http) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        yield session
        except Exception as exc:
            raise self._translate(_unwrap(exc)) from None

    def _translate(self, exc: BaseException) -> Exception:
        if isinstance(exc, McpError):
            if exc.code == UNAUTHORIZED:
                return McpCallError("auth", f"未通过 MCP 服务认证: {exc.message}")
            return McpCallError("protocol", f"MCP 服务返回错误 [{exc.code}]: {exc.message}")
        if isinstance(exc, (httpx2.HTTPError, OSError)):
            return McpCallError("network", f"连不上 MCP 服务 {self.url}: {exc}")
        if isinstance(exc, Exception):
            return exc
        return McpCallError("protocol", f"未知异常: {exc}")

    # ---------- 异步接口 ----------

    async def alist_tools(self, token: str | None = None) -> list[ToolInfo]:
        async with self._session(token) as session:
            result = await session.list_tools()
        return [ToolInfo(t.name, t.description or "", t.input_schema or {}) for t in result.tools]

    async def acall_tool(
        self, name: str, arguments: dict | None = None, token: str | None = None
    ) -> ToolResult:
        async with self._session(token) as session:
            result = await session.call_tool(name, arguments or {})
        text = "\n".join(c.text for c in result.content if type(c).__name__ == "TextContent")
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        return ToolResult(text=text, is_error=result.is_error, data=data)

    # ---------- 同步接口（Flask 视图里直接用）----------

    def list_tools(self, token: str | None = None) -> list[ToolInfo]:
        return self._run(self.alist_tools(token))

    def call_tool(
        self, name: str, arguments: dict | None = None, token: str | None = None
    ) -> ToolResult:
        return self._run(self.acall_tool(name, arguments, token))

    @staticmethod
    def _run(coro):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        coro.close()  # 协程已经创建但不执行，需要关掉，否则会有 "never awaited" 告警
        raise RuntimeError("已经在事件循环里，请改用 alist_tools / acall_tool")
