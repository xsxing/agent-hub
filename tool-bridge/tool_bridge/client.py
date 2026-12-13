"""MCP 客户端封装：基于官方 SDK 的异步调用，并把异常归类。

会话复用、按 token 隔离与空闲回收由 :mod:`tool_bridge.pool` 的原生异步会话池负责；
这里只保留异常翻译与结果模型。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

import httpx2
from mcp.client import ClientSession
from mcp.shared.exceptions import MCPError as McpError

from .pool import McpConnectionPool, McpPoolBusy, Operation, get_pool

# 与服务端约定：未通过认证时返回的 JSON-RPC 错误码
UNAUTHORIZED = -32001


class McpCallError(Exception):
    """调用 MCP 服务失败。

    kind:
      - "auth"      未携带令牌、令牌无效或已过期
      - "network"   连不上 MCP 服务
      - "protocol"  MCP 服务返回了协议错误
      - "busy"      池内没有可用会话（等待超过 acquire_timeout）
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


async def _list_tools_operation(session: ClientSession) -> list[ToolInfo]:
    result = await session.list_tools()
    return [ToolInfo(t.name, t.description or "", t.input_schema or {}) for t in result.tools]


def _call_tool_operation(name: str, arguments: dict | None):
    async def operation(session: ClientSession) -> ToolResult:
        result = await session.call_tool(name, arguments or {})
        text = "\n".join(
            getattr(c, "text", "") for c in result.content if type(c).__name__ == "TextContent"
        )
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        return ToolResult(text=text, is_error=result.is_error, data=data)

    return operation


class McpClient:
    def __init__(
        self,
        url: str,
        timeout: float = 10.0,
        pool: McpConnectionPool | None = None,
    ):
        self.url = url
        self.timeout = timeout
        # 默认池按事件循环延迟获取；测试可注入独立池以隔离状态。
        self._pool = pool

    def _ensure_pool(self) -> McpConnectionPool:
        if self._pool is None:
            self._pool = get_pool()
        return self._pool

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
        return await self._run(token, _list_tools_operation)

    async def acall_tool(
        self, name: str, arguments: dict | None = None, token: str | None = None
    ) -> ToolResult:
        return await self._run(token, _call_tool_operation(name, arguments))

    def snapshot(self) -> dict[str, Any]:
        """返回当前进程/事件循环内池的计数快照（不包含 token）。"""
        return self._ensure_pool().snapshot()

    async def _run(self, token: str | None, operation: Operation) -> Any:
        try:
            return await self._ensure_pool().run(self.url, token, operation, self.timeout)
        except asyncio.CancelledError:
            raise
        except McpPoolBusy as exc:
            raise McpCallError("busy", str(exc)) from None
        except TimeoutError as exc:
            raise McpCallError("network", f"调用 MCP 服务超时 {self.url}: {exc}") from None
        except Exception as exc:
            raise self._translate(_unwrap(exc)) from None

    async def aclose(self) -> None:
        """关闭该客户端使用的池（可重复调用）。"""
        if self._pool is not None:
            await self._pool.close_all()
