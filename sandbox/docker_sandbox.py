"""Docker 容器编排：按 ``(user_id, workspace_id)`` 创建/复用/回收 sandbox 容器。

安全设计（对应 design D3/D4/D5）：
- 容器参数完全由服务端配置决定，请求不能传入镜像、网络、挂载、capabilities；
- 固定 ``--network none``、只读根、非 root、cap-drop ALL、no-new-privileges、
  pids/内存/CPU 限制；
- 只绑定工作区目录 ``<volume Mountpoint>/<user_id>/workspaces/<workspace_id>``
  到 ``/workspace``；绝不把整个命名卷或 Docker socket 挂进容器；
- 子目录由一次性的 helper 容器在卷内创建，helper 不长期运行；
- labels ``agent-hub.sandbox=1`` / ``session_id`` / ``user_id`` / ``workspace_id``；
  容器复用、隔离与清理以 ``(user_id, workspace_id)`` 为准，``session_id`` 仅用于审计。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import socket as socket_module
import struct
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import docker
from docker.errors import DockerException, ImageNotFound, NotFound

logger = logging.getLogger("sandbox")

# 资源/路径常量（不随请求变化）
LABEL_KEY = "agent-hub.sandbox"
LABEL_VALUE = "1"
HELPER_LABEL = "agent-hub.sandbox.helper"
SANDBOX_USER = "1000:1000"
HELPER_USER = "0:0"
WORKSPACE_DIR = "/workspace"
HELPER_PATH = "/opt/sandbox/workspace_ops.py"
HELPER_VOLUME_DIR = "/volume"
TMPFS_SPEC = "rw,noexec,nosuid,size=64m"
TERMINAL_TIMEOUT_BINARY = "/usr/bin/timeout"
TERMINAL_TIMEOUT_GRACE_SECONDS = 2
# 只把这些变量传进容器，绝不继承宿主机的令牌/数据库 URL
TERMINAL_ENV: dict[str, str] = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": "/tmp",
    "TMPDIR": "/tmp",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "TERM": "dumb",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONIOENCODING": "utf-8",
}
TOOLS = frozenset({"terminal", "file_editor", "glob", "grep"})

# 容器作用域：(user_id, workspace_id)。同一工作区的所有会话复用同一容器，
# 不同工作区/用户互不复用。
Scope = tuple[int, str]


class SandboxError(Exception):
    """sandbox 业务错误；文本可直接返回给调用方（不含宿主内部细节）。"""


class SandboxCapacityError(SandboxError):
    """容器数达到上限且没有可回收的空闲容器。"""


def validate_user_id(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("user_id 必须是非负整数")
    return value


def validate_session_id(value: Any) -> str:
    """会话标识只能是单段路径名，避免路径拼接阶段就产生逃逸。"""
    if not isinstance(value, str) or not value:
        raise ValueError("session_id 必须是非空字符串")
    if value in (".", ".."):
        raise ValueError("session_id 不能是 . 或 ..")
    if "\x00" in value:
        raise ValueError("session_id 不能包含 NUL 字符")
    if "/" in value or "\\" in value or os.sep in value:
        raise ValueError("session_id 不能包含路径分隔符")
    if os.altsep and os.altsep in value:
        raise ValueError("session_id 不能包含路径分隔符")
    if len(value) > 255:
        raise ValueError("session_id 过长")
    return value


def validate_workspace_id(value: Any) -> str:
    """工作区标识（uuid 形态）只能是单段安全路径名。

    与 ``validate_session_id`` 同一套约束：非空、不是 ``.``/``..``、不含 NUL 与
    路径分隔符、长度受限。工作区 ID 会直接拼进卷内路径，必须先在此拒绝逃逸。
    """
    if not isinstance(value, str) or not value:
        raise ValueError("workspace_id 必须是非空字符串")
    if value in (".", ".."):
        raise ValueError("workspace_id 不能是 . 或 ..")
    if "\x00" in value:
        raise ValueError("workspace_id 不能包含 NUL 字符")
    if "/" in value or "\\" in value or os.sep in value:
        raise ValueError("workspace_id 不能包含路径分隔符")
    if os.altsep and os.altsep in value:
        raise ValueError("workspace_id 不能包含路径分隔符")
    if len(value) > 255:
        raise ValueError("workspace_id 过长")
    return value


def _env_int(environ: Mapping[str, str], name: str, default: int, *, minimum: int = 1) -> int:
    raw = environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 必须是整数") from exc
    return max(minimum, value)


def _env_float(
    environ: Mapping[str, str], name: str, default: float, *, minimum: float = 0.01
) -> float:
    raw = environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 必须是数字") from exc
    return max(minimum, value)


@dataclass(frozen=True)
class SandboxConfig:
    """sandbox 服务配置（全部来自环境变量，请求不能覆盖）。"""

    token: str
    image: str = "agent-hub-sandbox:local"
    volume: str = "agent-hub_agent-runtime-workspaces"
    max_containers: int = 20
    idle_seconds: int = 900
    memory_mb: int = 256
    cpus: float = 1.0
    pids_limit: int = 128
    exec_timeout: int = 30
    output_limit: int = 65536

    def __post_init__(self) -> None:
        if not isinstance(self.token, str) or not self.token:
            raise ValueError("SANDBOX_TOKEN 必须配置且非空")
        if not self.image:
            raise ValueError("SANDBOX_IMAGE 不能为空")
        if not self.volume:
            raise ValueError("WORKSPACE_VOLUME 不能为空")
        if self.max_containers < 1:
            raise ValueError("SANDBOX_MAX_CONTAINERS 至少为 1")
        if self.idle_seconds < 1:
            raise ValueError("SANDBOX_IDLE_SECONDS 至少为 1")
        if self.memory_mb < 1:
            raise ValueError("SANDBOX_MEMORY_MB 至少为 1")
        if self.cpus <= 0:
            raise ValueError("SANDBOX_CPUS 必须大于 0")
        if self.pids_limit < 1:
            raise ValueError("SANDBOX_PIDS_LIMIT 至少为 1")
        if self.exec_timeout < 1:
            raise ValueError("SANDBOX_EXEC_TIMEOUT 至少为 1")
        if self.output_limit < 1:
            raise ValueError("SANDBOX_OUTPUT_LIMIT 至少为 1")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> SandboxConfig:
        env = os.environ if environ is None else environ
        token = env.get("SANDBOX_TOKEN", "")
        if not isinstance(token, str) or not token:
            raise ValueError("SANDBOX_TOKEN 未配置：sandbox 服务拒绝启动")
        return cls(
            token=token,
            image=env.get("SANDBOX_IMAGE") or "agent-hub-sandbox:local",
            volume=env.get("WORKSPACE_VOLUME") or "agent-hub_agent-runtime-workspaces",
            max_containers=_env_int(env, "SANDBOX_MAX_CONTAINERS", 20),
            idle_seconds=_env_int(env, "SANDBOX_IDLE_SECONDS", 900),
            memory_mb=_env_int(env, "SANDBOX_MEMORY_MB", 256),
            cpus=_env_float(env, "SANDBOX_CPUS", 1.0),
            pids_limit=_env_int(env, "SANDBOX_PIDS_LIMIT", 128),
            exec_timeout=_env_int(env, "SANDBOX_EXEC_TIMEOUT", 30),
            output_limit=_env_int(env, "SANDBOX_OUTPUT_LIMIT", 65536),
        )


@dataclass
class _ContainerState:
    container: Any
    last_used: float


def _observation(ok: bool, text: str, data: Any = None) -> dict[str, Any]:
    return {"ok": ok, "text": text, "data": data}


def _truncate_text(text: str, limit: int) -> tuple[str, bool]:
    limit = max(1, int(limit))
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text, False
    return encoded[:limit].decode("utf-8", errors="replace"), True


def _decode(data: Any) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    if isinstance(data, str):
        return data
    return str(data)


def _call_with_deadline(fn: Callable[[], Any], timeout: float) -> Any:
    """在后台线程执行阻塞调用；超过 timeout 返回 ``None``（超时哨兵）。"""
    box: dict[str, Any] = {}

    def runner() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001 - 传给调用线程处理
            box["error"] = exc

    thread = threading.Thread(target=runner, name="sandbox-exec", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        return None
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _raw_socket(sock: Any) -> Any:
    """docker-py 的 socket=True 可能返回 SocketIO；真正可读写的是底层 _sock。"""
    return getattr(sock, "_sock", sock)


def _socket_sendall(sock: Any, data: bytes) -> None:
    raw = _raw_socket(sock)
    if hasattr(raw, "sendall"):
        raw.sendall(data)
    elif hasattr(sock, "write"):
        sock.write(data)
        sock.flush()
    else:  # pragma: no cover - 兜底
        os.write(raw.fileno(), data)


def _socket_recv(sock: Any, size: int) -> bytes:
    if hasattr(sock, "recv"):
        return sock.recv(size)
    if hasattr(sock, "read"):
        return sock.read(size)
    return os.read(sock.fileno(), size)  # pragma: no cover - 兜底


def _recv_exactly(sock: Any, size: int) -> bytes | None:
    chunks = bytearray()
    while len(chunks) < size:
        chunk = _socket_recv(sock, size - len(chunks))
        if not chunk:
            return None
        chunks += chunk
    return bytes(chunks)


def _read_demux_frames(sock: Any) -> tuple[bytes, bytes]:
    """读取 Docker exec 的 8 字节帧头多路复用流，返回 (stdout, stderr)。"""
    stdout = bytearray()
    stderr = bytearray()
    while True:
        header = _recv_exactly(sock, 8)
        if header is None:
            break
        stream, size = struct.unpack(">BxxxL", header)
        payload = _recv_exactly(sock, size) if size else b""
        if payload is None:
            break
        if stream == 2:
            stderr += payload
        else:
            stdout += payload
    return bytes(stdout), bytes(stderr)


class DockerSandboxManager:
    """维护 ``(user_id, workspace_id) -> container`` 映射并执行四类工作区工具。"""

    def __init__(
        self,
        config: SandboxConfig,
        client: Any | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.config = config
        self._client = client
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._states: dict[Scope, _ContainerState] = {}
        self._active: dict[Scope, int] = {}

    # -- 客户端 -------------------------------------------------------

    @property
    def client(self) -> Any:
        if self._client is None:
            try:
                self._client = docker.from_env(
                    timeout=max(30, self.config.exec_timeout + 10),
                )
            except DockerException as exc:  # pragma: no cover - 依赖运行环境
                raise SandboxError("sandbox 无法连接 Docker") from exc
        return self._client

    # -- 对外执行入口 -------------------------------------------------

    def execute(
        self,
        user_id: int,
        session_id: str,
        tool: str,
        arguments: dict[str, Any],
        workspace_id: str,
    ) -> dict[str, Any]:
        validate_user_id(user_id)
        validate_session_id(session_id)
        validate_workspace_id(workspace_id)
        if tool not in TOOLS:
            raise ValueError(f"未知的工具: {tool}")
        if not isinstance(arguments, dict):
            raise ValueError("arguments 必须是 JSON 对象")
        # 便宜的参数校验放在创建容器之前，避免无效请求白占一个容器
        if tool == "terminal":
            command = arguments.get("command")
            if not isinstance(command, str) or not command.strip():
                return _observation(False, "terminal 需要非空 command 参数")

        key: Scope = (user_id, workspace_id)
        started = time.monotonic()
        ok = False
        try:
            container = self._acquire(key, session_id)
            try:
                result = self._dispatch_with_retry(key, session_id, container, tool, arguments)
            finally:
                with self._lock:
                    remaining = self._active.get(key, 1) - 1
                    if remaining > 0:
                        self._active[key] = remaining
                    else:
                        self._active.pop(key, None)
                    state = self._states.get(key)
                    if state is not None:
                        state.last_used = self._clock()
            ok = bool(result.get("ok"))
            return result
        except SandboxError as exc:
            logger.warning(
                "sandbox tool failed tool=%s user=%s session=%s error=%s",
                tool,
                user_id,
                session_id,
                type(exc).__name__,
            )
            return _observation(False, str(exc))
        except (NotFound, DockerException) as exc:
            logger.warning(
                "sandbox tool failed tool=%s user=%s session=%s error=%s",
                tool,
                user_id,
                session_id,
                type(exc).__name__,
            )
            return _observation(False, "sandbox 容器操作失败（Docker API 错误）")
        except Exception as exc:  # noqa: BLE001 - API 边界不向调用方抛异常
            logger.warning(
                "sandbox tool failed tool=%s user=%s session=%s error=%s",
                tool,
                user_id,
                session_id,
                type(exc).__name__,
            )
            return _observation(False, "sandbox 工具执行失败")
        finally:
            logger.info(
                "sandbox tool=%s user=%s session=%s ok=%s duration_ms=%d",
                tool,
                user_id,
                session_id,
                ok,
                int((time.monotonic() - started) * 1000),
            )

    def _dispatch_with_retry(
        self,
        key: Scope,
        session_id: str,
        container: Any,
        tool: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            return self._dispatch(container, tool, arguments)
        except NotFound:
            # 容器被外部删除：清理映射后重建一次。当前请求已经计入 active，
            # 这里不再走 _acquire（避免重复计数），直接在同一把锁内重建。
            with self._lock:
                self._states.pop(key, None)
                container = self._get_or_create_locked(key, session_id)
            return self._dispatch(container, tool, arguments)

    def _dispatch(self, container: Any, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if tool == "terminal":
            return self._terminal(container, arguments)
        return self._helper_tool(container, tool, arguments)

    # -- terminal -----------------------------------------------------

    def _terminal(self, container: Any, arguments: dict[str, Any]) -> dict[str, Any]:
        command = arguments.get("command")
        if not isinstance(command, str) or not command.strip():
            return _observation(False, "terminal 需要非空 command 参数")
        timeout = max(1, int(self.config.exec_timeout))
        output_limit = max(1, int(self.config.output_limit))
        # 容器内用 coreutils timeout 包住 bash：超时会向进程组发 TERM，再有
        # --kill-after 兜底 SIGKILL；外层线程 deadline 防止 Docker API 卡死。
        wrapped = [
            TERMINAL_TIMEOUT_BINARY,
            "--signal=TERM",
            f"--kill-after={TERMINAL_TIMEOUT_GRACE_SECONDS}s",
            f"{timeout}s",
            "/bin/bash",
            "-lc",
            command,
        ]

        def run() -> Any:
            return container.exec_run(
                wrapped,
                stdout=True,
                stderr=True,
                demux=True,
                workdir=WORKSPACE_DIR,
                user=SANDBOX_USER,
                environment=dict(TERMINAL_ENV),
            )

        outcome = _call_with_deadline(run, timeout + TERMINAL_TIMEOUT_GRACE_SECONDS + 3)
        if outcome is None:
            # 容器内 timeout 未能结束（Docker/exec 卡死）：直接杀掉容器，
            # 工作区仍在卷里，下次调用会按需重建。
            self._kill_current(container)
            return _observation(
                False,
                f"[timeout] 命令执行超时（超过 {timeout} 秒），已终止。",
                {
                    "command": command,
                    "exit_code": None,
                    "timed_out": True,
                    "truncated": False,
                },
            )

        try:
            exit_code, output = outcome
        except TypeError, ValueError:
            return _observation(False, "terminal 执行结果异常")
        if isinstance(output, tuple):
            stdout_raw, stderr_raw = output
        else:
            stdout_raw, stderr_raw = output, None

        stdout_text = _decode(stdout_raw)
        stderr_text = _decode(stderr_raw)
        body = stdout_text
        if stderr_text:
            body += ("[stderr]\n" if body and not body.endswith("\n") else "") + stderr_text
        body, truncated = _truncate_text(body, output_limit)

        timed_out = exit_code == 124
        if timed_out:
            header = f"[timeout] 命令执行超时（超过 {timeout} 秒），已终止。"
            ok = False
        else:
            header = f"exit code: {exit_code}"
            ok = exit_code == 0
        text = header
        if body:
            text += "\n" + body
        if truncated:
            text += f"\n[truncated] 输出超过 {output_limit} 字节，已截断"
        return _observation(
            ok,
            text,
            {
                "command": command,
                "exit_code": exit_code,
                "timed_out": timed_out,
                "truncated": truncated,
            },
        )

    # -- file_editor / glob / grep ------------------------------------

    def _helper_tool(self, container: Any, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        payload = json.dumps(arguments, ensure_ascii=False).encode("utf-8")
        env = dict(TERMINAL_ENV)
        env["SANDBOX_OUTPUT_LIMIT"] = str(max(1, int(self.config.output_limit)))
        env["SANDBOX_EXEC_TIMEOUT"] = str(max(1, int(self.config.exec_timeout)))
        cmd = ["python3", HELPER_PATH, tool]
        try:
            exit_code, stdout, stderr = self._exec_with_stdin(
                container,
                cmd,
                payload,
                timeout=max(1, int(self.config.exec_timeout)) + 2,
                environment=env,
            )
        except TimeoutError:
            return _observation(
                False,
                f"[timeout] 工具执行超时（超过 {self.config.exec_timeout} 秒）",
            )

        raw = stdout.strip()
        if not raw:
            return _observation(
                False,
                f"工具执行失败（退出码 {exit_code}）",
            )
        try:
            result = json.loads(raw.decode("utf-8"))
        except UnicodeDecodeError, json.JSONDecodeError:
            return _observation(False, "工具执行失败：返回内容不是合法 JSON")
        if not isinstance(result, dict):
            return _observation(False, "工具执行失败：返回格式非法")
        text = result.get("text")
        if not isinstance(text, str):
            text = ""
        return _observation(bool(result.get("ok")), text, result.get("data"))

    def _exec_with_stdin(
        self,
        container: Any,
        cmd: list[str],
        payload: bytes,
        *,
        timeout: float,
        environment: dict[str, str],
    ) -> tuple[int | None, bytes, bytes]:
        """通过 Docker 低层 exec API 把 JSON 写到 stdin 并读取 demux 输出。"""
        api = self.client.api
        exec_id = api.exec_create(
            container.id,
            cmd,
            stdin=True,
            stdout=True,
            stderr=True,
            tty=False,
            user=SANDBOX_USER,
            workdir=WORKSPACE_DIR,
            environment=dict(environment),
        )["Id"]
        sock = api.exec_start(exec_id, detach=False, tty=False, socket=True)
        raw = _raw_socket(sock)
        try:
            try:
                raw.settimeout(timeout)
            except AttributeError, OSError:
                pass
            try:
                _socket_sendall(sock, payload)
            except OSError:
                pass  # helper 提前退出时写 stdin 可能失败，仍尝试读取结果
            try:
                raw.shutdown(socket_module.SHUT_WR)
            except AttributeError, OSError:
                pass
            stdout, stderr = _read_demux_frames(sock)
        finally:
            # 先关闭 urllib3 response（否则 SocketIO 被回收时会再次 flush 已关闭的
            # 缓冲区，产生 "I/O operation on closed file" 噪音）。
            response = getattr(sock, "_response", None)
            try:
                if response is not None:
                    response.close()
                else:
                    sock.close()
            except AttributeError, OSError, ValueError:
                pass
            try:
                sock.close()
            except AttributeError, OSError, ValueError:
                pass
        info = api.exec_inspect(exec_id)
        return info.get("ExitCode"), stdout, stderr

    # -- 容器生命周期 -------------------------------------------------

    def _acquire(self, key: Scope, session_id: str) -> Any:
        with self._lock:
            self._reap_idle_locked()
            try:
                container = self._get_or_create_locked(key, session_id)
            except SandboxError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "sandbox container acquire failed user=%s workspace=%s error=%s",
                    key[0],
                    key[1],
                    type(exc).__name__,
                )
                raise SandboxError("无法准备 sandbox 容器") from exc
            # 在同一把锁内标记为使用中，避免刚创建就被容量/空闲回收选中
            self._active[key] = self._active.get(key, 0) + 1
            return container

    def _get_or_create_locked(self, key: Scope, session_id: str) -> Any:
        state = self._states.get(key)
        if state is not None:
            try:
                state.container.reload()
                if getattr(state.container, "status", None) != "running":
                    state.container.start()
                state.last_used = self._clock()
                return state.container
            except NotFound:
                self._states.pop(key, None)
            except DockerException:
                self._states.pop(key, None)
                self._remove_container(state.container)

        existing = self._find_labeled_locked(key)
        if existing is not None:
            try:
                existing.reload()
                if getattr(existing, "status", None) != "running":
                    existing.start()
            except NotFound:
                existing = None
            except DockerException:
                existing = None
            if existing is not None:
                self._states[key] = _ContainerState(existing, self._clock())
                return existing

        self._ensure_capacity_locked()
        host_dir = self._ensure_scope_dir(key)
        container = self._create_container(key, session_id, host_dir)
        self._states[key] = _ContainerState(container, self._clock())
        return container

    def _find_labeled_locked(self, key: Scope) -> Any | None:
        user_id, workspace_id = key
        containers = self.client.containers.list(
            all=True,
            filters={
                "label": [
                    f"{LABEL_KEY}={LABEL_VALUE}",
                    f"workspace_id={workspace_id}",
                    f"user_id={user_id}",
                ]
            },
        )
        return containers[0] if containers else None

    def _ensure_capacity_locked(self) -> None:
        attempted: set[str] = set()
        while True:
            containers = self.client.containers.list(
                all=True, filters={"label": f"{LABEL_KEY}={LABEL_VALUE}"}
            )
            if len(containers) < self.config.max_containers:
                return
            victim = self._pick_victim_locked(containers)
            if victim is None:
                raise SandboxCapacityError("sandbox 容器数已达上限且没有可回收的空闲容器")
            victim_id = str(getattr(victim, "id", ""))
            if victim_id in attempted:
                # 删除失败（例如 Docker API 拒绝），避免无限循环
                raise SandboxCapacityError("无法回收 sandbox 容器，容器数已达上限")
            attempted.add(victim_id)
            self._remove_container(victim)
            self._forget_container_locked(victim)

    def _pick_victim_locked(self, containers: list[Any]) -> Any | None:
        by_id: dict[str, tuple[Scope, _ContainerState]] = {}
        for key, state in self._states.items():
            by_id[str(getattr(state.container, "id", ""))] = (key, state)
        candidates: list[tuple[int, float | str, Any]] = []
        for container in containers:
            entry = by_id.get(str(getattr(container, "id", "")))
            if entry is not None:
                key_obj, state = entry
                if self._active.get(key_obj, 0) > 0:
                    continue
                candidates.append((0, state.last_used, container))
            else:
                created = ""
                try:
                    created = str(container.attrs.get("Created", ""))
                except AttributeError:
                    created = ""
                candidates.append((1, created, container))
        if not candidates:
            return None
        return min(candidates, key=lambda item: (item[0], item[1]))[2]

    def _forget_container_locked(self, container: Any) -> None:
        for key, state in list(self._states.items()):
            if state.container is container or state.container.id == container.id:
                self._states.pop(key, None)
                self._active.pop(key, None)

    def _remove_container(self, container: Any) -> None:
        try:
            container.stop(timeout=1)
        except NotFound, DockerException, AttributeError:
            pass
        except Exception:  # noqa: BLE001
            pass
        try:
            container.remove(force=True)
        except NotFound, DockerException, AttributeError:
            pass
        except Exception:  # noqa: BLE001
            pass

    def _kill_current(self, container: Any) -> None:
        try:
            container.kill()
        except Exception:  # noqa: BLE001
            pass
        self._remove_container(container)
        with self._lock:
            self._forget_container_locked(container)

    def _inspect_volume(self, name: str) -> dict[str, Any]:
        """兼容 DockerClient（无 inspect_volume）与低层 APIClient。"""
        inspector = getattr(self.client, "inspect_volume", None)
        if callable(inspector):
            return cast(dict[str, Any], inspector(name))
        return self.client.api.inspect_volume(name)

    def _ensure_scope_dir(self, key: Scope) -> str:
        """在命名卷内创建工作区目录，返回宿主机 bind 源（只挂该子目录）。

        路径：``<user_id>/workspaces/<workspace_id>``。
        """
        user_id, workspace_id = key
        try:
            volume = self._inspect_volume(self.config.volume)
        except NotFound as exc:
            raise SandboxError("工作区卷不存在，无法创建工作目录") from exc
        except DockerException as exc:
            raise SandboxError("无法读取工作区卷信息") from exc
        mountpoint = volume.get("Mountpoint") if isinstance(volume, dict) else None
        if not isinstance(mountpoint, str) or not mountpoint:
            raise SandboxError("无法定位工作区卷挂载点")
        volume_path = f"{HELPER_VOLUME_DIR}/{user_id}/workspaces/{workspace_id}"
        host_path = Path(mountpoint) / str(user_id) / "workspaces" / workspace_id
        self._run_directory_helper(volume_path)
        return str(host_path)

    def _run_directory_helper(self, volume_path: str) -> None:
        script = 'mkdir -p -- "$1" && chown 1000:1000 -- "$1" && chmod 700 -- "$1"'
        helper = None
        try:
            helper = self.client.containers.create(
                self.config.image,
                command=["/bin/bash", "-c", script, "bash", volume_path],
                working_dir=HELPER_VOLUME_DIR,
                labels={HELPER_LABEL: LABEL_VALUE},
                network_mode="none",
                read_only=True,
                user=HELPER_USER,
                volumes={self.config.volume: {"bind": HELPER_VOLUME_DIR, "mode": "rw"}},
                mem_limit="64m",
                pids_limit=32,
            )
            helper.start()
            result = helper.wait(timeout=30)
            status = result.get("StatusCode") if isinstance(result, dict) else result
            if status != 0:
                raise SandboxError("无法创建工作区目录")
        except SandboxError:
            raise
        except NotFound as exc:
            raise SandboxError("sandbox 镜像或工作区卷不存在") from exc
        except DockerException as exc:
            raise SandboxError("无法创建工作区目录（Docker API 错误）") from exc
        finally:
            if helper is not None:
                try:
                    helper.remove(force=True)
                except Exception:  # noqa: BLE001
                    pass

    def _create_container(self, key: Scope, session_id: str, host_dir: str) -> Any:
        user_id, workspace_id = key
        labels = {
            LABEL_KEY: LABEL_VALUE,
            "session_id": session_id,
            "user_id": str(user_id),
            "workspace_id": workspace_id,
        }
        try:
            container = self.client.containers.create(
                self.config.image,
                command=["sleep", "infinity"],
                name=self._container_name(key),
                labels=labels,
                working_dir=WORKSPACE_DIR,
                network_mode="none",
                read_only=True,
                tmpfs={"/tmp": TMPFS_SPEC},
                user=SANDBOX_USER,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
                pids_limit=int(self.config.pids_limit),
                mem_limit=f"{int(self.config.memory_mb)}m",
                memswap_limit=f"{int(self.config.memory_mb)}m",
                nano_cpus=int(self.config.cpus * 1_000_000_000),
                volumes={host_dir: {"bind": WORKSPACE_DIR, "mode": "rw"}},
                environment=dict(TERMINAL_ENV),
                privileged=False,
            )
            container.start()
        except ImageNotFound as exc:
            raise SandboxError("sandbox 镜像不可用，请先构建 SANDBOX_IMAGE") from exc
        except DockerException as exc:
            logger.warning("sandbox container create failed error=%s", type(exc).__name__)
            raise SandboxError("无法启动 sandbox 容器") from exc
        return container

    @staticmethod
    def _container_name(key: Scope) -> str:
        """容器名由完整作用域 ``(user_id, workspace_id)`` 派生。

        使用 ``workspace`` 命名空间前缀对 workspace_id 取哈希，避免与历史容器
        名称撞名。
        """
        user_id, workspace_id = key
        digest = hashlib.sha256(f"workspace:{workspace_id}".encode()).hexdigest()[:16]
        return f"agent-hub-sb-{user_id}-workspace-{digest}"

    # -- 清理 ---------------------------------------------------------

    def _reap_idle_locked(self) -> None:
        now = self._clock()
        idle = int(self.config.idle_seconds)
        for key, state in list(self._states.items()):
            if self._active.get(key, 0) > 0:
                continue
            if now - state.last_used >= idle:
                self._remove_container(state.container)
                self._states.pop(key, None)

    def reap_idle(self) -> int:
        """回收空闲超过 TTL 的容器，返回移除数量。"""
        removed = 0
        with self._lock:
            now = self._clock()
            idle = int(self.config.idle_seconds)
            for key, state in list(self._states.items()):
                if self._active.get(key, 0) > 0:
                    continue
                if now - state.last_used >= idle:
                    self._remove_container(state.container)
                    self._states.pop(key, None)
                    removed += 1
        return removed

    def remove_workspace(self, user_id: int, workspace_id: str) -> int:
        """按 labels 移除某个工作区的容器（工作区删除/保留期清理）。"""
        validate_user_id(user_id)
        validate_workspace_id(workspace_id)
        key: Scope = (user_id, workspace_id)
        removed = 0
        with self._lock:
            state = self._states.pop(key, None)
            if state is not None:
                self._remove_container(state.container)
                self._active.pop(key, None)
                removed += 1
            containers = self.client.containers.list(
                all=True,
                filters={
                    "label": [
                        f"{LABEL_KEY}={LABEL_VALUE}",
                        f"workspace_id={workspace_id}",
                        f"user_id={user_id}",
                    ]
                },
            )
            for container in containers:
                self._remove_container(container)
                self._forget_container_locked(container)
                removed += 1
        return removed

    def remove_all(self) -> int:
        """移除所有带 ``agent-hub.sandbox=1`` 标签的容器。"""
        removed = 0
        with self._lock:
            for key, state in list(self._states.items()):
                self._remove_container(state.container)
                self._states.pop(key, None)
                removed += 1
            containers = self.client.containers.list(
                all=True, filters={"label": f"{LABEL_KEY}={LABEL_VALUE}"}
            )
            for container in containers:
                self._remove_container(container)
                self._forget_container_locked(container)
                removed += 1
            # 崩溃遗留的短生命周期 helper 也一并清理
            helpers = self.client.containers.list(
                all=True, filters={"label": f"{HELPER_LABEL}={LABEL_VALUE}"}
            )
            for helper in helpers:
                self._remove_container(helper)
                removed += 1
        return removed


__all__ = [
    "DockerSandboxManager",
    "SandboxCapacityError",
    "SandboxConfig",
    "SandboxError",
    "TOOLS",
    "TERMINAL_ENV",
    "validate_session_id",
    "validate_user_id",
    "validate_workspace_id",
]
