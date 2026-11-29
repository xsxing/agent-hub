"""sandbox 内部 HTTP 服务：健康检查与工作区工具 API。

契约::

    GET  /health               -> {"status": "ok"}
    POST /v1/tools/<tool>      -> {"ok": bool, "text": str, "data": any|null}
    Header: X-Sandbox-Token: <SANDBOX_TOKEN>

- 缺少/错误的令牌返回 401；请求体或工具名非法返回 400；
- 工具级失败（命令非零退出、路径逃逸、配额、超时、Docker 错误）返回 200 + ok=false；
- 服务不发布宿主机端口，只监听 compose 网络；日志不记录命令、文件内容或令牌。
"""

from __future__ import annotations

import hmac
import logging
import os
import threading
import time

from flask import Flask, jsonify, request

from .docker_sandbox import (
    TOOLS,
    DockerSandboxManager,
    SandboxConfig,
    validate_session_id,
    validate_user_id,
)

logger = logging.getLogger("sandbox")

TOKEN_HEADER = "X-Sandbox-Token"
DEFAULT_PORT = 8000


def _token_matches(expected: str, provided: str) -> bool:
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))


def _unauthorized(text: str = "未授权：缺少或无效的 sandbox 令牌"):
    return jsonify({"ok": False, "text": text, "data": None}), 401


def _bad_request(text: str):
    return jsonify({"ok": False, "text": text, "data": None}), 400


def create_app(
    config: SandboxConfig | None = None,
    manager: DockerSandboxManager | None = None,
) -> Flask:
    """构造 Flask 应用；测试可注入 ``SandboxConfig`` 与假 manager。"""
    cfg = config if config is not None else SandboxConfig.from_env()
    sandbox_manager = manager if manager is not None else DockerSandboxManager(cfg)

    app = Flask(__name__)
    app.config["SANDBOX_CONFIG"] = cfg
    app.extensions["sandbox_manager"] = sandbox_manager

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    @app.post("/v1/tools/<tool>")
    def run_tool(tool: str):
        expected = app.config["SANDBOX_CONFIG"].token
        provided = request.headers.get(TOKEN_HEADER, "")
        if not _token_matches(expected, provided):
            return _unauthorized()

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _bad_request("请求体必须是 JSON 对象")

        try:
            user_id = validate_user_id(payload.get("user_id"))
            session_id = validate_session_id(payload.get("session_id"))
        except ValueError as exc:
            return _bad_request(str(exc))

        arguments = payload.get("arguments")
        if not isinstance(arguments, dict):
            return _bad_request("arguments 必须是 JSON 对象")

        if tool not in TOOLS:
            return _bad_request(f"未知的工作区工具: {tool}")

        try:
            result = sandbox_manager.execute(user_id, session_id, tool, arguments)
        except ValueError as exc:  # 正常已在上方校验；防御性兜底
            return _bad_request(str(exc))
        except Exception as exc:  # noqa: BLE001 - 工具边界不返回 500 细节
            logger.warning(
                "sandbox tool failed tool=%s user=%s session=%s error=%s",
                tool,
                user_id,
                session_id,
                type(exc).__name__,
            )
            return jsonify({"ok": False, "text": "sandbox 工具执行失败", "data": None})

        if not isinstance(result, dict):
            return jsonify({"ok": False, "text": "sandbox 工具返回格式非法", "data": None})
        text = result.get("text")
        return jsonify(
            {
                "ok": bool(result.get("ok")),
                "text": text if isinstance(text, str) else "",
                "data": result.get("data"),
            }
        )

    return app


def _start_cleanup_thread(manager: DockerSandboxManager, idle_seconds: int) -> threading.Thread:
    """启动后台空闲回收线程（进程内只启动一次，失败不影响主服务）。"""
    interval = max(5, min(60, max(5, int(idle_seconds) // 2)))

    def loop() -> None:
        while True:
            time.sleep(interval)
            try:
                manager.reap_idle()
            except Exception as exc:  # noqa: BLE001
                logger.warning("sandbox idle cleanup failed error=%s", type(exc).__name__)

    thread = threading.Thread(target=loop, name="sandbox-idle-cleanup", daemon=True)
    thread.start()
    return thread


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
    app = create_app(config, manager)
    _start_cleanup_thread(manager, config.idle_seconds)
    logger.info(
        "sandbox service listening on :%d image=%s volume=%s",
        DEFAULT_PORT,
        config.image,
        config.volume,
    )
    app.run(host="0.0.0.0", port=DEFAULT_PORT, threaded=True, debug=False, use_reloader=False)
    return 0


if __name__ == "__main__":  # pragma: no cover - 容器入口
    raise SystemExit(main())
