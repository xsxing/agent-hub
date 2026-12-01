"""sandbox 内部 HTTP 服务（FastAPI/ASGI）：健康检查与工作区工具 API。

契约::

    GET  /health               -> {"status": "ok"}
    POST /v1/tools/{tool}      -> {"ok": bool, "text": str, "data": any|null}
    Header: X-Sandbox-Token: <SANDBOX_TOKEN>

- 缺少/错误的令牌返回 401，工具名或会话参数非法返回 400，错误体统一为
  ``{"detail": {"code": "...", "message": "..."}}``；
- 请求体结构/类型不合法由 FastAPI 返回默认 422（``{"detail": [...]}``），不自定义处理器；
- 工具级失败（命令非零退出、路径逃逸、配额、超时、Docker 错误）返回 200 + ok=false；
- 服务不发布宿主机端口，只监听 compose 网络；日志不记录命令、文件内容或令牌。

运行时：``create_app()`` 返回 FastAPI 应用；uvicorn 通过模块级 ``app`` 加载
（``uvicorn sandbox.service:app``），也可用 ``python -m sandbox.service`` 启动。
Docker SDK 是同步库，所有容器操作都在 ``run_in_threadpool`` 中执行，避免阻塞事件循环。
内部契约不对浏览器暴露：``/docs``、``/redoc`` 与 ``/openapi.json`` 均关闭。
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from .docker_sandbox import (
    TOOLS,
    DockerSandboxManager,
    SandboxConfig,
    validate_session_id,
    validate_user_id,
    validate_workspace_id,
)

logger = logging.getLogger("sandbox")

TOKEN_HEADER = "X-Sandbox-Token"
DEFAULT_PORT = 8000
DEFAULT_HOST = "0.0.0.0"


def _token_matches(expected: str, provided: str) -> bool:
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))


class ToolRequest(BaseModel):
    """``POST /v1/tools/{tool}`` 的请求体。

    结构/类型错误由 FastAPI 返回默认 422；不接受字符串形式的 ``user_id``
    （``strict=True``），也不接受额外的容器参数（默认忽略，不能覆盖服务端配置）。

    ``session_id`` 必填，仅用于审计；``workspace_id`` 必填，sandbox 按工作区
    复用容器并只挂载该工作区目录。
    """

    model_config = ConfigDict(strict=True)

    user_id: int
    session_id: str
    workspace_id: str
    arguments: dict[str, Any]


def _detail(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


def _require_token(request: Request) -> None:
    """FastAPI 依赖：在执行业务逻辑前校验内部令牌。"""
    config: SandboxConfig | None = request.app.state.sandbox_config
    if config is None:  # pragma: no cover - 未经过 lifespan 且未注入配置
        raise HTTPException(
            status_code=503,
            detail=_detail("service_unavailable", "sandbox 服务尚未完成初始化"),
        )
    provided = request.headers.get(TOKEN_HEADER, "")
    if not _token_matches(config.token, provided):
        raise HTTPException(
            status_code=401,
            detail=_detail("unauthorized", "未授权：缺少或无效的 sandbox 令牌"),
        )


def _cleanup_interval(idle_seconds: int) -> int:
    return max(5, min(60, max(5, int(idle_seconds) // 2)))


async def _cleanup_loop(manager: DockerSandboxManager, idle_seconds: int) -> None:
    """后台空闲回收循环：同步的 ``reap_idle`` 在线程池执行，不阻塞请求。"""
    interval = _cleanup_interval(idle_seconds)
    while True:
        await asyncio.sleep(interval)
        try:
            await run_in_threadpool(manager.reap_idle)
        except Exception as exc:  # noqa: BLE001 - 回收失败不影响主服务
            logger.warning("sandbox idle cleanup failed error=%s", type(exc).__name__)


def create_app(
    config: SandboxConfig | None = None,
    manager: DockerSandboxManager | None = None,
) -> FastAPI:
    """构造 FastAPI 应用；测试可注入 ``SandboxConfig`` 与假 manager。

    未显式传入 config/manager 时（uvicorn 加载模块级 ``app``），配置在 lifespan
    启动阶段从环境变量读取并按 ``SandboxConfig.from_env`` 的规则自检，缺失时
    抛出异常阻止服务启动。
    """
    cfg = config if config is not None else (manager.config if manager is not None else None)
    sandbox_manager = manager
    if sandbox_manager is None and cfg is not None:
        sandbox_manager = DockerSandboxManager(cfg)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal cfg, sandbox_manager
        if sandbox_manager is None:
            cfg = SandboxConfig.from_env()
            sandbox_manager = DockerSandboxManager(cfg)
        if cfg is None:
            cfg = sandbox_manager.config
        app.state.sandbox_config = cfg
        app.state.sandbox_manager = sandbox_manager
        cleanup = asyncio.create_task(_cleanup_loop(sandbox_manager, cfg.idle_seconds))
        try:
            yield
        finally:
            cleanup.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cleanup

    app = FastAPI(
        title="Agent Hub sandbox",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.sandbox_config = cfg
    app.state.sandbox_manager = sandbox_manager

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/tools/{tool}", dependencies=[Depends(_require_token)])
    async def run_tool(tool: str, payload: ToolRequest, request: Request) -> JSONResponse:
        sandbox_manager: DockerSandboxManager | None = request.app.state.sandbox_manager
        if sandbox_manager is None:  # pragma: no cover - 未经过 lifespan 且未注入 manager
            raise HTTPException(
                status_code=503,
                detail=_detail("service_unavailable", "sandbox 服务尚未完成初始化"),
            )

        try:
            user_id = validate_user_id(payload.user_id)
            session_id = validate_session_id(payload.session_id)
            workspace_id = validate_workspace_id(payload.workspace_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=_detail("invalid_request", str(exc)),
            ) from exc

        if tool not in TOOLS:
            raise HTTPException(
                status_code=400,
                detail=_detail("unknown_tool", f"未知的工作区工具: {tool}"),
            )

        try:
            # Docker SDK 是同步的：必须离开事件循环执行，保证慢工具不阻塞 /health。
            result = await run_in_threadpool(
                sandbox_manager.execute,
                user_id,
                session_id,
                tool,
                payload.arguments,
                workspace_id=workspace_id,
            )
        except ValueError as exc:  # 正常已在上方校验；防御性兜底
            raise HTTPException(
                status_code=400,
                detail=_detail("invalid_request", str(exc)),
            ) from exc
        except Exception as exc:  # noqa: BLE001 - 工具边界不返回 500 细节
            logger.warning(
                "sandbox tool failed tool=%s user=%s session=%s error=%s",
                tool,
                user_id,
                session_id,
                type(exc).__name__,
            )
            return JSONResponse(content={"ok": False, "text": "sandbox 工具执行失败", "data": None})

        if not isinstance(result, dict):
            return JSONResponse(
                content={"ok": False, "text": "sandbox 工具返回格式非法", "data": None}
            )
        text = result.get("text")
        return JSONResponse(
            content={
                "ok": bool(result.get("ok")),
                "text": text if isinstance(text, str) else "",
                "data": result.get("data"),
            }
        )

    return app


# uvicorn 入口：``uvicorn sandbox.service:app``。配置在 lifespan 中从环境变量读取，
# 缺少 SANDBOX_TOKEN 时启动失败。
app = create_app()


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        config = SandboxConfig.from_env()
    except ValueError as exc:
        logger.error("sandbox 配置错误: %s", exc)
        return 2
    manager = DockerSandboxManager(config)
    logger.info(
        "sandbox service listening on :%d image=%s volume=%s",
        DEFAULT_PORT,
        config.image,
        config.volume,
    )
    uvicorn.run(
        create_app(config, manager=manager),
        host=DEFAULT_HOST,
        port=DEFAULT_PORT,
        log_level=os.environ.get("LOG_LEVEL", "info").lower(),
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - 容器入口
    raise SystemExit(main())
