"""ASGI 测试辅助：异步 HTTP 客户端、异步 Alembic 升级与真实端口服务器。

迁移到 FastAPI 后，测试不再使用 Flask ``test_client``：
- :func:`async_client` 在进程内通过 ``ASGITransport`` 直接调用应用；
- :func:`live_server` 在后台线程启动真实 uvicorn，供需要走网络的集成测试使用；
- :func:`alembic_upgrade_async` 在后台线程执行 Alembic（env.py 自行管理引擎）。
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx
import uvicorn
from alembic import command
from alembic.config import Config
from starlette.types import ASGIApp


def async_client(
    app: ASGIApp,
    *,
    base_url: str = "http://testserver",
    **kwargs: Any,
) -> httpx.AsyncClient:
    """构造直接调用 ASGI 应用的异步客户端。"""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base_url, **kwargs)


async def alembic_upgrade_async(url: str, ini_path: str, revision: str = "head") -> None:
    """把 ``url`` 指向的库迁移到 ``revision``。

    升级本身是同步调用，放进线程执行，避免在当前事件循环里嵌套 ``asyncio.run``。
    """
    cfg = Config(ini_path)
    cfg.attributes["url"] = url
    await asyncio.to_thread(command.upgrade, cfg, revision)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextlib.contextmanager
def live_server(app: ASGIApp, *, host: str = "127.0.0.1") -> Iterator[str]:
    """在后台线程启动真实 uvicorn，返回 base URL；退出时关闭服务。"""
    port = _free_port()
    config = uvicorn.Config(app, host=host, port=port, log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            if not thread.is_alive():
                raise RuntimeError("uvicorn 线程在启动前退出")
            time.sleep(0.05)
        else:
            raise RuntimeError("uvicorn 未能在 10 秒内启动")
        yield f"http://{host}:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
