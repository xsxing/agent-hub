"""sandbox 服务单测：假 Docker 客户端覆盖容器规格、工具执行、路径安全与生命周期。

不依赖真实 Docker daemon；真实容器集成验证由部署冒烟完成。HTTP 层通过
``tests.asgi_utils.async_client`` 以异步 ASGI 方式调用 FastAPI 应用。
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import struct
import threading
from pathlib import Path

import pytest
from docker.errors import ImageNotFound, NotFound

from sandbox import docker_sandbox as ds
from sandbox.docker_sandbox import DockerSandboxManager, SandboxConfig
from sandbox.runtime import workspace_ops
from sandbox.service import create_app
from tests.asgi_utils import async_client

TOKEN = "test-token"
TOKEN_HEADER = "X-Sandbox-Token"


# ---------------------------------------------------------------------------
# 假 Docker 客户端
# ---------------------------------------------------------------------------


def _frames(stdout: bytes = b"", stderr: bytes = b"") -> bytes:
    data = b""
    if stdout:
        data += struct.pack(">BxxxL", 1, len(stdout)) + stdout
    if stderr:
        data += struct.pack(">BxxxL", 2, len(stderr)) + stderr
    return data


class FakeSocket:
    def __init__(self, payload: bytes) -> None:
        self._data = payload
        self._read = 0
        self.sent = b""
        self.closed = False
        self.timeout = None

    def settimeout(self, value) -> None:
        self.timeout = value

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def shutdown(self, how) -> None:  # noqa: ARG002
        pass

    def recv(self, size: int) -> bytes:
        if self._read >= len(self._data):
            return b""
        chunk = self._data[self._read : self._read + size]
        self._read += len(chunk)
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeAPI:
    def __init__(self) -> None:
        self.exec_calls: list[dict] = []
        self.exec_result: dict = {"stdout": b"", "stderr": b"", "exit_code": 0}
        self.last_socket: FakeSocket | None = None
        self._counter = 0
        self.raise_error: Exception | None = None

    def exec_create(self, container_id, cmd, **kwargs):
        if self.raise_error is not None:
            raise self.raise_error
        self._counter += 1
        self.exec_calls.append({"container_id": container_id, "cmd": cmd, "kwargs": kwargs})
        return {"Id": f"exec-{self._counter}"}

    def exec_start(self, exec_id, **kwargs):  # noqa: ARG002
        assert kwargs.get("socket") is True
        self.last_socket = FakeSocket(
            _frames(self.exec_result["stdout"], self.exec_result["stderr"])
        )
        return self.last_socket

    def exec_inspect(self, exec_id):  # noqa: ARG002
        return {"ExitCode": self.exec_result["exit_code"]}


class FakeContainer:
    def __init__(self, client, image, command, kwargs) -> None:
        self.client = client
        self.image = image
        self.command = command
        self.create_kwargs = dict(kwargs)
        client._counter += 1
        self.id = f"cid{client._counter}"
        self.name = kwargs.get("name") or f"generated-{self.id}"
        self.labels = dict(kwargs.get("labels") or {})
        self.status = "created"
        self.attrs = {"Created": "2026-01-01T00:00:00Z"}
        self.removed = False
        self.exec_calls: list[dict] = []
        self.wait_code = 0

    def start(self) -> None:
        self.status = "running"

    def reload(self) -> None:
        if self.removed:
            raise NotFound("container gone")

    def exec_run(self, cmd, **kwargs):
        self.exec_calls.append({"cmd": cmd, "kwargs": kwargs})
        if self.client.exec_handler is not None:
            return self.client.exec_handler(cmd, kwargs)
        return (0, (b"", b""))

    def wait(self, timeout=None):  # noqa: ARG002
        return {"StatusCode": self.wait_code}

    def stop(self, timeout=None) -> None:  # noqa: ARG002
        self.status = "exited"

    def kill(self) -> None:
        self.status = "dead"

    def remove(self, force=False) -> None:  # noqa: ARG002
        self.removed = True
        self.status = "removed"
        self.client.containers._remove(self)


class FakeContainers:
    def __init__(self, client) -> None:
        self.client = client
        self.items: list[FakeContainer] = []

    def create(self, image, command=None, **kwargs):
        if self.client.create_error is not None:
            raise self.client.create_error
        container = FakeContainer(self.client, image, command, kwargs)
        self.items.append(container)
        self.client.created.append(container)
        return container

    def list(self, all=False, filters=None):  # noqa: ARG002
        result = list(self.items)
        filters = filters or {}
        label_filters = filters.get("label")
        if isinstance(label_filters, str):
            label_filters = [label_filters]
        for raw in label_filters or []:
            key, _, value = raw.partition("=")
            result = [item for item in result if item.labels.get(key) == value]
        return result

    def get(self, ident):
        for item in self.items:
            if item.id == ident or item.name == ident:
                return item
        raise NotFound("not found")

    def _remove(self, container) -> None:
        if container in self.items:
            self.items.remove(container)


class FakeClient:
    def __init__(self, mountpoint: Path) -> None:
        self.mountpoint = Path(mountpoint)
        self._counter = 0
        self.created: list[FakeContainer] = []
        self.containers = FakeContainers(self)
        self.api = FakeAPI()
        self.exec_handler = None
        self.create_error: Exception | None = None
        self.inspect_volume_calls: list[str] = []

    def inspect_volume(self, name):
        self.inspect_volume_calls.append(name)
        return {"Mountpoint": str(self.mountpoint), "Name": name}

    # -- 测试辅助 -----------------------------------------------------
    def main_containers(self) -> list[FakeContainer]:
        return [
            c
            for c in self.created
            if c.labels.get(ds.LABEL_KEY) == ds.LABEL_VALUE and not c.removed
        ]

    def helper_containers(self) -> list[FakeContainer]:
        # 包含已删除的 helper，便于断言「创建过一次、用完即删」
        return [c for c in self.created if c.labels.get(ds.HELPER_LABEL) == ds.LABEL_VALUE]


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def config() -> SandboxConfig:
    return SandboxConfig(token=TOKEN, volume="agent-hub_agent-runtime-workspaces")


@pytest.fixture
def fake_client(tmp_path) -> FakeClient:
    return FakeClient(tmp_path)


@pytest.fixture
def manager(config, fake_client) -> DockerSandboxManager:
    return DockerSandboxManager(config, client=fake_client)


@pytest.fixture
async def client(config, manager):
    application = create_app(config, manager=manager)
    async with async_client(application) as async_http_client:
        yield async_http_client


async def _post(client, tool: str, *, token: str | None = TOKEN, **payload):
    headers = {TOKEN_HEADER: token} if token is not None else {}
    return await client.post(f"/v1/tools/{tool}", json=payload, headers=headers)


WORKSPACE_A = "11111111-1111-1111-1111-111111111111"
WORKSPACE_B = "22222222-2222-2222-2222-222222222222"
WORKSPACE_C = "33333333-3333-3333-3333-333333333333"


def _payload(user_id=7, session_id="session-a", arguments=None, workspace_id=WORKSPACE_A):
    return {
        "user_id": user_id,
        "session_id": session_id,
        "workspace_id": workspace_id,
        "arguments": arguments if arguments is not None else {"command": "echo hi"},
    }


def _json_result(text: str, ok: bool = True, data=None) -> bytes:
    return json.dumps({"ok": ok, "text": text, "data": data}, ensure_ascii=False).encode()


# ---------------------------------------------------------------------------
# 健康检查 / 鉴权 / 请求校验
# ---------------------------------------------------------------------------


async def test_health_ok_without_token(client):
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_internal_docs_are_disabled(client, path):
    response = await client.get(path)
    assert response.status_code == 404


@pytest.mark.parametrize("token", [None, "", "wrong-token"])
async def test_missing_or_bad_token_returns_401(client, fake_client, token):
    response = await _post(client, "terminal", token=token, **_payload())
    assert response.status_code == 401
    body = response.json()
    assert set(body) == {"detail"}
    assert body["detail"]["code"] == "unauthorized"
    assert "令牌" in body["detail"]["message"]
    assert fake_client.created == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"user_id": 7},
        {"user_id": "7", "session_id": "s", "workspace_id": WORKSPACE_A, "arguments": {}},
        {"user_id": True, "session_id": "s", "workspace_id": WORKSPACE_A, "arguments": {}},
        {"user_id": 7, "session_id": "s", "workspace_id": WORKSPACE_A, "arguments": []},
    ],
)
async def test_invalid_payload_returns_default_422(client, fake_client, body):
    response = await client.post("/v1/tools/terminal", json=body, headers={TOKEN_HEADER: TOKEN})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list) and detail
    assert fake_client.created == []


@pytest.mark.parametrize(
    "body",
    [
        {"user_id": -1, "session_id": "s", "workspace_id": WORKSPACE_A, "arguments": {}},
        {"user_id": 7, "session_id": "..", "workspace_id": WORKSPACE_A, "arguments": {}},
        {"user_id": 7, "session_id": "a/b", "workspace_id": WORKSPACE_A, "arguments": {}},
    ],
)
async def test_semantic_payload_errors_use_detail_envelope(client, fake_client, body):
    response = await client.post("/v1/tools/terminal", json=body, headers={TOKEN_HEADER: TOKEN})
    assert response.status_code == 400
    payload = response.json()
    assert set(payload) == {"detail"}
    assert payload["detail"]["code"] == "invalid_request"
    assert payload["detail"]["message"]
    assert fake_client.created == []


@pytest.mark.parametrize(
    "workspace_id",
    ["", ".", "..", "a/b", "a\\b", "a\x00b", "x" * 256],
)
async def test_invalid_workspace_id_returns_400(client, fake_client, workspace_id):
    body = {
        "user_id": 7,
        "session_id": "s",
        "workspace_id": workspace_id,
        "arguments": {},
    }
    response = await client.post("/v1/tools/terminal", json=body, headers={TOKEN_HEADER: TOKEN})
    assert response.status_code == 400
    payload = response.json()
    assert set(payload) == {"detail"}
    assert payload["detail"]["code"] == "invalid_request"
    assert "workspace_id" in payload["detail"]["message"]
    assert fake_client.created == []


@pytest.mark.parametrize("workspace_id", [7, True, [], {}])
async def test_workspace_id_wrong_type_returns_422(client, fake_client, workspace_id):
    body = {
        "user_id": 7,
        "session_id": "s",
        "workspace_id": workspace_id,
        "arguments": {},
    }
    response = await client.post("/v1/tools/terminal", json=body, headers={TOKEN_HEADER: TOKEN})
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)
    assert fake_client.created == []


async def test_missing_workspace_id_returns_422(client, fake_client):
    body = {"user_id": 7, "session_id": "s", "arguments": {}}
    response = await client.post("/v1/tools/terminal", json=body, headers={TOKEN_HEADER: TOKEN})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list)
    assert any(item.get("loc", [])[-1:] == ["workspace_id"] for item in detail)
    assert fake_client.created == []


async def test_invalid_json_body_returns_default_422(client):
    response = await client.post(
        "/v1/tools/terminal",
        content="not-json",
        headers={TOKEN_HEADER: TOKEN, "Content-Type": "text/plain"},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list) and detail


async def test_unknown_tool_returns_400(client, fake_client):
    response = await _post(
        client,
        "shell",
        **_payload(arguments={"command": "echo hi"}),
    )
    assert response.status_code == 400
    payload = response.json()
    assert set(payload) == {"detail"}
    assert payload["detail"]["code"] == "unknown_tool"
    assert fake_client.created == []


async def test_terminal_missing_command_is_tool_failure_without_container(client, fake_client):
    response = await _post(client, "terminal", **_payload(arguments={"command": "  "}))
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    assert "command" in payload["text"]
    assert fake_client.created == []


# ---------------------------------------------------------------------------
# 容器规格 / 挂载
# ---------------------------------------------------------------------------


async def test_workspace_scope_container_spec_mount_and_labels(client, fake_client, tmp_path):
    fake_client.exec_handler = lambda cmd, kwargs: (0, (b"ok\n", b""))
    response = await _post(
        client,
        "terminal",
        **_payload(
            user_id=7,
            session_id="sess-a",
            workspace_id=WORKSPACE_A,
            arguments={"command": "x"},
        ),
    )
    assert response.status_code == 200
    assert response.json()["ok"] is True

    containers = fake_client.main_containers()
    assert len(containers) == 1
    container = containers[0]
    kwargs = container.create_kwargs

    assert container.image == "agent-hub-sandbox:local"
    assert container.command == ["sleep", "infinity"]
    # labels 带 workspace_id；session_id 仅用于审计
    assert container.labels == {
        ds.LABEL_KEY: ds.LABEL_VALUE,
        "session_id": "sess-a",
        "user_id": "7",
        "workspace_id": WORKSPACE_A,
    }
    # 只挂工作区子目录：<volume>/<user>/workspaces/<workspace_id>
    expected_source = str(tmp_path / "7" / "workspaces" / WORKSPACE_A)
    assert kwargs["volumes"] == {expected_source: {"bind": "/workspace", "mode": "rw"}}
    assert "agent-hub_agent-runtime-workspaces" not in kwargs["volumes"]
    assert all("docker.sock" not in source for source in kwargs["volumes"])

    # 资源限制与安全参数保持不变
    assert kwargs["network_mode"] == "none"
    assert kwargs["read_only"] is True
    assert kwargs["tmpfs"] == {"/tmp": "rw,noexec,nosuid,size=64m"}
    assert kwargs["user"] == "1000:1000"
    assert kwargs["cap_drop"] == ["ALL"]
    assert kwargs["security_opt"] == ["no-new-privileges"]
    assert kwargs["pids_limit"] == 128
    assert kwargs["mem_limit"] == "256m"
    assert kwargs["nano_cpus"] == 1_000_000_000
    assert kwargs["working_dir"] == "/workspace"
    assert kwargs["privileged"] is False
    assert "ports" not in kwargs

    # helper 容器：短期存在、只临时挂整个卷用于 mkdir，用完即删
    helpers = fake_client.helper_containers()
    assert len(helpers) == 1
    helper = helpers[0]
    assert helper.create_kwargs["volumes"] == {
        "agent-hub_agent-runtime-workspaces": {"bind": "/volume", "mode": "rw"}
    }
    assert helper.create_kwargs["network_mode"] == "none"
    assert helper.create_kwargs["user"] == "0:0"
    assert helper.removed is True
    assert f"/volume/7/workspaces/{WORKSPACE_A}" in helper.command
    assert fake_client.inspect_volume_calls == ["agent-hub_agent-runtime-workspaces"]

    # 容器名由完整作用域派生，且带 workspace 命名空间
    assert container.name.startswith("agent-hub-sb-7-workspace-")
    assert container.name != DockerSandboxManager._container_name((7, WORKSPACE_B))

    # 同工作区再次调用复用容器，且不再跑目录 helper
    await _post(
        client,
        "terminal",
        **_payload(
            user_id=7, session_id="sess-a", workspace_id=WORKSPACE_A, arguments={"command": "y"}
        ),
    )
    assert len(fake_client.main_containers()) == 1
    assert len(fake_client.helper_containers()) == 1


async def test_terminal_exec_uses_bash_and_container_limits(client, fake_client):
    records: list[dict] = []

    def handler(cmd, kwargs):
        records.append({"cmd": cmd, "kwargs": kwargs})
        return (0, (b"done\n", b""))

    fake_client.exec_handler = handler
    await _post(client, "terminal", **_payload(arguments={"command": "printf done"}))
    assert len(records) == 1
    cmd = records[0]["cmd"]
    assert cmd[0] == ds.TERMINAL_TIMEOUT_BINARY
    assert cmd[-3:] == ["/bin/bash", "-lc", "printf done"]
    assert "-k" not in cmd and any(arg.startswith("--kill-after=") for arg in cmd)
    kwargs = records[0]["kwargs"]
    assert kwargs["demux"] is True
    assert kwargs["user"] == "1000:1000"
    assert kwargs["workdir"] == "/workspace"
    assert set(kwargs["environment"]) >= {"PATH", "HOME", "LANG", "TERM"}


# ---------------------------------------------------------------------------
# 工具执行
# ---------------------------------------------------------------------------


async def test_terminal_success_nonzero_and_stderr(client, fake_client):
    fake_client.exec_handler = lambda cmd, kwargs: (0, (b"hello\n", b""))
    payload = (
        await _post(client, "terminal", **_payload(arguments={"command": "echo hello"}))
    ).json()
    assert payload["ok"] is True
    assert payload["text"].startswith("exit code: 0")
    assert "hello" in payload["text"]
    assert payload["data"]["exit_code"] == 0

    fake_client.exec_handler = lambda cmd, kwargs: (2, (b"out", b"boom\n"))
    payload = (await _post(client, "terminal", **_payload(arguments={"command": "false"}))).json()
    assert payload["ok"] is False
    assert "exit code: 2" in payload["text"]
    assert "[stderr]" in payload["text"] and "boom" in payload["text"]


async def test_terminal_timeout_and_output_truncation(config, fake_client):
    small = dataclasses.replace(config, output_limit=16)
    manager = DockerSandboxManager(small, client=fake_client)
    application = create_app(small, manager=manager)

    async with async_client(application) as local_client:
        fake_client.exec_handler = lambda cmd, kwargs: (0, (b"x" * 200, b""))
        payload = (
            await _post(local_client, "terminal", **_payload(arguments={"command": "big"}))
        ).json()
        assert payload["data"]["truncated"] is True
        assert "[truncated]" in payload["text"]

        fake_client.exec_handler = lambda cmd, kwargs: (124, (b"partial", b""))
        payload = (
            await _post(local_client, "terminal", **_payload(arguments={"command": "sleep 999"}))
        ).json()
        assert payload["ok"] is False
        assert payload["data"]["timed_out"] is True
        assert "[timeout]" in payload["text"]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("file_editor", {"command": "view", "path": "a.txt"}),
        ("glob", {"pattern": "**/*.py", "path": "."}),
        ("grep", {"pattern": "needle", "path": ".", "include": "*.py"}),
    ],
)
async def test_helper_tools_use_stdin_json(client, fake_client, tool, arguments):
    fake_client.api.exec_result = {
        "stdout": _json_result("tool result", data={"ok": 1}),
        "stderr": b"",
        "exit_code": 0,
    }
    response = await _post(
        client,
        tool,
        **_payload(arguments=arguments),
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "text": "tool result", "data": {"ok": 1}}

    call = fake_client.api.exec_calls[-1]
    assert call["cmd"] == ["python3", "/opt/sandbox/workspace_ops.py", tool]
    assert call["kwargs"]["stdin"] is True
    assert call["kwargs"]["user"] == "1000:1000"
    assert call["kwargs"]["workdir"] == "/workspace"
    assert json.loads(fake_client.api.last_socket.sent) == arguments
    env = call["kwargs"]["environment"]
    assert env["SANDBOX_OUTPUT_LIMIT"] == "65536"
    assert env["SANDBOX_EXEC_TIMEOUT"] == "30"


async def test_helper_tool_failure_returns_ok_false(client, fake_client):
    fake_client.api.exec_result = {
        "stdout": _json_result("路径不安全，已拒绝: ..", ok=False),
        "stderr": b"",
        "exit_code": 0,
    }
    payload = (
        await _post(
            client, "file_editor", **_payload(arguments={"command": "view", "path": "../x"})
        )
    ).json()
    assert payload["ok"] is False
    assert "路径不安全" in payload["text"]

    fake_client.api.exec_result = {"stdout": b"not-json", "stderr": b"", "exit_code": 0}
    payload = (await _post(client, "glob", **_payload(arguments={"pattern": "*.py"}))).json()
    assert payload["ok"] is False
    assert "JSON" in payload["text"]

    fake_client.api.exec_result = {"stdout": b"", "stderr": b"", "exit_code": 3}
    payload = (await _post(client, "grep", **_payload(arguments={"pattern": "x"}))).json()
    assert payload["ok"] is False
    assert "退出码 3" in payload["text"]


async def test_helper_socket_timeout_returns_readable_error(client, fake_client):
    fake_client.api.exec_result = {"stdout": b"", "stderr": b"", "exit_code": 0}

    class SlowSocket(FakeSocket):
        def recv(self, size):  # noqa: ARG002
            raise TimeoutError("timed out")

    def slow_exec_start(exec_id, **kwargs):  # noqa: ARG001
        return SlowSocket(b"")

    fake_client.api.exec_start = slow_exec_start
    payload = (await _post(client, "glob", **_payload(arguments={"pattern": "*"}))).json()
    assert payload["ok"] is False
    assert "[timeout]" in payload["text"]


async def test_docker_error_is_readable_and_does_not_leak_paths(client, fake_client):
    fake_client.create_error = ImageNotFound("missing image")
    payload = (await _post(client, "terminal", **_payload())).json()
    assert payload["ok"] is False
    assert "镜像" in payload["text"]
    assert "/var/lib/docker" not in payload["text"]

    fake_client.create_error = None
    fake_client.exec_handler = lambda cmd, kwargs: (_ for _ in ()).throw(RuntimeError("secret"))
    payload = (await _post(client, "terminal", **_payload())).json()
    assert payload["ok"] is False
    assert payload["text"] == "sandbox 工具执行失败"


# ---------------------------------------------------------------------------
# 异步并发边界
# ---------------------------------------------------------------------------


async def test_health_stays_responsive_while_slow_tool_runs(config):
    started = threading.Event()
    release = threading.Event()

    class SlowManager:
        def execute(self, user_id, session_id, tool, arguments, workspace_id=None):  # noqa: ARG002
            started.set()
            if not release.wait(timeout=5):
                raise RuntimeError("slow tool did not finish")
            return {"ok": True, "text": "done", "data": None}

    application = create_app(config, manager=SlowManager())
    async with async_client(application) as probe_client:
        tool_request = asyncio.create_task(
            probe_client.post(
                "/v1/tools/terminal",
                json=_payload(arguments={"command": "sleep 999"}),
                headers={TOKEN_HEADER: TOKEN},
            )
        )
        # 等待工具进入执行（execute 在线程池中运行，事件循环仍然可用）
        for _ in range(500):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set(), "慢工具未开始执行"

        health_response = await asyncio.wait_for(probe_client.get("/health"), timeout=1.0)
        assert health_response.status_code == 200
        assert health_response.json() == {"status": "ok"}

        release.set()
        tool_response = await asyncio.wait_for(tool_request, timeout=5.0)
    assert tool_response.status_code == 200
    assert tool_response.json() == {"ok": True, "text": "done", "data": None}


# ---------------------------------------------------------------------------
# 生命周期
# ---------------------------------------------------------------------------


async def test_workspace_container_reused_across_sessions(client, fake_client):
    fake_client.exec_handler = lambda cmd, kwargs: (0, (b"", b""))
    # 同一工作区的两个会话必须复用同一个容器与同一份挂载
    await _post(
        client,
        "terminal",
        **_payload(user_id=1, session_id="sess-a", workspace_id=WORKSPACE_A),
    )
    await _post(
        client,
        "terminal",
        **_payload(user_id=1, session_id="sess-b", workspace_id=WORKSPACE_A),
    )
    containers = fake_client.main_containers()
    assert len(containers) == 1
    assert containers[0].labels["workspace_id"] == WORKSPACE_A
    assert len(fake_client.helper_containers()) == 1  # 目录只创建一次


async def test_different_workspaces_are_isolated(client, fake_client, tmp_path):
    fake_client.exec_handler = lambda cmd, kwargs: (0, (b"", b""))
    await _post(
        client,
        "terminal",
        **_payload(user_id=1, session_id="sess-a", workspace_id=WORKSPACE_A),
    )
    await _post(
        client,
        "terminal",
        **_payload(user_id=1, session_id="sess-b", workspace_id=WORKSPACE_B),
    )
    await _post(
        client,
        "terminal",
        **_payload(user_id=2, session_id="sess-c", workspace_id=WORKSPACE_A),
    )

    containers = fake_client.main_containers()
    assert len(containers) == 3
    assert {c.labels["workspace_id"] for c in containers} == {WORKSPACE_A, WORKSPACE_B}
    sources = [next(iter(c.create_kwargs["volumes"])) for c in containers]
    assert len(set(sources)) == 3
    assert str(tmp_path / "1" / "workspaces" / WORKSPACE_A) in sources
    assert str(tmp_path / "1" / "workspaces" / WORKSPACE_B) in sources
    assert str(tmp_path / "2" / "workspaces" / WORKSPACE_A) in sources
    assert len({c.name for c in containers}) == 3


async def test_remove_workspace_only_removes_that_workspace(client, fake_client, manager):
    fake_client.exec_handler = lambda cmd, kwargs: (0, (b"", b""))
    await _post(
        client,
        "terminal",
        **_payload(user_id=1, session_id="sess-a", workspace_id=WORKSPACE_A),
    )
    await _post(
        client,
        "terminal",
        **_payload(user_id=1, session_id="sess-b", workspace_id=WORKSPACE_B),
    )
    assert len(fake_client.main_containers()) == 2

    removed = manager.remove_workspace(1, WORKSPACE_A)
    assert removed == 1
    remaining = {c.labels["workspace_id"] for c in fake_client.main_containers()}
    assert remaining == {WORKSPACE_B}
    # 移除后再次使用同一工作区会重建容器
    await _post(
        client,
        "terminal",
        **_payload(user_id=1, session_id="sess-c", workspace_id=WORKSPACE_A),
    )
    assert len(fake_client.main_containers()) == 2


async def test_idle_reap_removes_container_and_recreates(config, fake_client):
    now = [0.0]
    manager = DockerSandboxManager(config, client=fake_client, clock=lambda: now[0])
    application = create_app(config, manager=manager)
    fake_client.exec_handler = lambda cmd, kwargs: (0, (b"", b""))

    async with async_client(application) as local_client:
        await _post(local_client, "terminal", **_payload(session_id="s1"))
        assert len(fake_client.main_containers()) == 1
        now[0] = config.idle_seconds + 1
        assert manager.reap_idle() == 1
        assert fake_client.main_containers() == []

        await _post(local_client, "terminal", **_payload(session_id="s1"))
        assert len(fake_client.main_containers()) == 1
        assert len(fake_client.helper_containers()) == 2


async def test_max_containers_lru_eviction(config, fake_client):
    now = [0.0]
    config = dataclasses.replace(config, max_containers=2)
    manager = DockerSandboxManager(config, client=fake_client, clock=lambda: now[0])
    application = create_app(config, manager=manager)
    fake_client.exec_handler = lambda cmd, kwargs: (0, (b"", b""))

    async with async_client(application) as local_client:
        now[0] = 1
        await _post(
            local_client,
            "terminal",
            **_payload(session_id="s1", workspace_id=WORKSPACE_A),
        )
        now[0] = 2
        await _post(
            local_client,
            "terminal",
            **_payload(session_id="s2", workspace_id=WORKSPACE_B),
        )
        now[0] = 3
        await _post(
            local_client,
            "terminal",
            **_payload(session_id="s3", workspace_id=WORKSPACE_C),
        )

    remaining = {c.labels["workspace_id"] for c in fake_client.main_containers()}
    assert remaining == {WORKSPACE_B, WORKSPACE_C}
    assert len(fake_client.main_containers()) == 2


def test_capacity_error_when_all_containers_active(config, fake_client):
    config = dataclasses.replace(config, max_containers=1)
    manager = DockerSandboxManager(config, client=fake_client)
    fake_client.exec_handler = lambda cmd, kwargs: (0, (b"", b""))
    manager._acquire((1, WORKSPACE_A), "s1")  # 标记 active
    try:
        with pytest.raises(ds.SandboxCapacityError):
            manager._acquire((1, WORKSPACE_B), "s2")
    finally:
        manager._active.clear()


async def test_remove_all_cleans_labeled_containers(client, fake_client, manager):
    fake_client.exec_handler = lambda cmd, kwargs: (0, (b"", b""))
    await _post(client, "terminal", **_payload(session_id="s1", workspace_id=WORKSPACE_A))
    await _post(client, "terminal", **_payload(session_id="s2", workspace_id=WORKSPACE_B))
    assert manager.remove_all() >= 2
    assert fake_client.main_containers() == []


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


def test_config_defaults_and_required_token():
    with pytest.raises(ValueError):
        SandboxConfig.from_env({})
    config = SandboxConfig.from_env({"SANDBOX_TOKEN": "x"})
    assert config.image == "agent-hub-sandbox:local"
    assert config.volume == "agent-hub_agent-runtime-workspaces"
    assert config.max_containers == 20
    assert config.idle_seconds == 900
    assert config.memory_mb == 256
    assert config.cpus == 1.0
    assert config.pids_limit == 128
    assert config.exec_timeout == 30
    assert config.output_limit == 65536

    custom = SandboxConfig.from_env(
        {
            "SANDBOX_TOKEN": "x",
            "SANDBOX_IMAGE": "img:tag",
            "WORKSPACE_VOLUME": "vol",
            "SANDBOX_MAX_CONTAINERS": "3",
            "SANDBOX_IDLE_SECONDS": "7",
            "SANDBOX_MEMORY_MB": "64",
            "SANDBOX_CPUS": "0.5",
            "SANDBOX_PIDS_LIMIT": "16",
            "SANDBOX_EXEC_TIMEOUT": "5",
            "SANDBOX_OUTPUT_LIMIT": "1024",
        }
    )
    assert custom.image == "img:tag"
    assert custom.volume == "vol"
    assert custom.max_containers == 3
    assert custom.idle_seconds == 7
    assert custom.memory_mb == 64
    assert custom.cpus == 0.5
    assert custom.pids_limit == 16
    assert custom.exec_timeout == 5
    assert custom.output_limit == 1024


async def test_request_cannot_override_container_parameters(client, fake_client):
    fake_client.exec_handler = lambda cmd, kwargs: (0, (b"", b""))
    payload = {
        "user_id": 7,
        "session_id": "s",
        "workspace_id": WORKSPACE_A,
        "arguments": {"command": "echo x"},
        # 以下字段必须被忽略
        "image": "evil:latest",
        "network": "host",
        "volumes": {"/": {"bind": "/host", "mode": "rw"}},
        "cap_add": ["SYS_ADMIN"],
        "privileged": True,
        "user": "0:0",
    }
    response = await client.post("/v1/tools/terminal", json=payload, headers={TOKEN_HEADER: TOKEN})
    assert response.status_code == 200
    container = fake_client.main_containers()[0]
    kwargs = container.create_kwargs
    assert container.image == "agent-hub-sandbox:local"
    assert kwargs["network_mode"] == "none"
    assert kwargs["user"] == "1000:1000"
    assert kwargs["privileged"] is False
    assert "cap_add" not in kwargs
    assert list(kwargs["volumes"]) == [
        str(fake_client.mountpoint / "7" / "workspaces" / WORKSPACE_A)
    ]


# ---------------------------------------------------------------------------
# workspace_ops：路径安全、配额、读写/搜索
# ---------------------------------------------------------------------------


def _run(tool: str, arguments: dict, root: Path) -> dict:
    return workspace_ops.run_tool(tool, arguments, root=root)


def test_workspace_ops_file_editor_roundtrip(tmp_path):
    result = _run(
        "file_editor",
        {"command": "create", "path": "dir/a.txt", "file_text": "hello\nworld\n"},
        tmp_path,
    )
    assert result["ok"] is True
    assert (tmp_path / "dir" / "a.txt").read_text() == "hello\nworld\n"

    result = _run("file_editor", {"command": "view", "path": "dir/a.txt"}, tmp_path)
    assert result["ok"] is True
    assert result["data"]["content"] == "hello\nworld\n"

    result = _run(
        "file_editor",
        {"command": "str_replace", "path": "dir/a.txt", "old_str": "world", "new_str": "there"},
        tmp_path,
    )
    assert result["ok"] is True
    assert (tmp_path / "dir" / "a.txt").read_text() == "hello\nthere\n"

    result = _run(
        "file_editor",
        {"command": "insert", "path": "dir/a.txt", "insert_line": 1, "new_str": "middle"},
        tmp_path,
    )
    assert result["ok"] is True
    assert (tmp_path / "dir" / "a.txt").read_text() == "hello\nmiddle\nthere\n"


def test_workspace_ops_rejects_path_escape(tmp_path):
    (tmp_path / "a.txt").write_text("ok")

    for path in ("../outside", "/etc/passwd", "a/../../etc/passwd"):
        result = _run("file_editor", {"command": "view", "path": path}, tmp_path)
        assert result["ok"] is False
        assert "路径" in result["text"]

    (tmp_path / "link").symlink_to("/etc")
    result = _run("file_editor", {"command": "view", "path": "link/passwd"}, tmp_path)
    assert result["ok"] is False
    assert "路径" in result["text"]

    result = _run("glob", {"pattern": "../*.py"}, tmp_path)
    assert result["ok"] is False
    result = _run("grep", {"pattern": "x", "path": ".."}, tmp_path)
    assert result["ok"] is False
    result = _run("grep", {"pattern": "x", "include": "/etc/*"}, tmp_path)
    assert result["ok"] is False


def test_workspace_ops_quota(tmp_path, monkeypatch):
    too_big = "x" * (workspace_ops.MAX_FILE_BYTES + 1)
    result = _run(
        "file_editor", {"command": "create", "path": "big.txt", "file_text": too_big}, tmp_path
    )
    assert result["ok"] is False
    assert "配额" in result["text"]
    assert not (tmp_path / "big.txt").exists()

    monkeypatch.setattr(workspace_ops, "MAX_WORKSPACE_FILES", 1)
    assert (
        _run("file_editor", {"command": "create", "path": "one.txt", "file_text": "1"}, tmp_path)[
            "ok"
        ]
        is True
    )
    result = _run(
        "file_editor", {"command": "create", "path": "two.txt", "file_text": "2"}, tmp_path
    )
    assert result["ok"] is False
    assert "配额" in result["text"]


def test_workspace_ops_glob_and_grep(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("def needle():\n    pass\n")
    (tmp_path / "src" / "b.txt").write_text("needle here\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "ignored.py").write_text("needle\n")

    glob = _run("glob", {"pattern": "**/*.py"}, tmp_path)
    assert glob["ok"] is True
    assert glob["data"]["matches"] == ["src/a.py"]

    grep = _run("grep", {"pattern": "needle", "include": "*.py"}, tmp_path)
    assert grep["ok"] is True
    assert grep["data"]["matches"] == ["src/a.py:1:def needle():"]

    none = _run("grep", {"pattern": "missing"}, tmp_path)
    assert none["ok"] is True
    assert none["text"] == "未找到匹配项"

    bad_regex = _run("grep", {"pattern": "["}, tmp_path)
    assert bad_regex["ok"] is False
    assert "正则" in bad_regex["text"]


def test_workspace_ops_output_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("SANDBOX_OUTPUT_LIMIT", "32")
    (tmp_path / "a.txt").write_text("0123456789" * 20)
    result = _run("file_editor", {"command": "view", "path": "a.txt"}, tmp_path)
    assert result["ok"] is True
    assert "[truncated]" in result["text"]
    assert len(result["text"].encode("utf-8")) < 200
