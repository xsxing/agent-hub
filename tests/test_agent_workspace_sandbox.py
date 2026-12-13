"""Sandbox 工作区工具源：配置、HTTP 契约、错误映射与启动 fail fast。

对应 ``add-workspace-sandbox`` 的 Agent Runtime 集成部分：
- 启用工作区工具时只允许 ``SandboxToolSource``，缺少 URL 时启动/构造失败；
- 四个工具的定义与本地 ``WorkspaceToolSource`` 完全一致；
- 请求体 ``{user_id, session_id, workspace_id, arguments}``、``X-Sandbox-Token`` 头与
  ``{ok, text, data}`` 响应映射；
- 网络/HTTP/超时/格式错误都转为 ``Observation(ok=False)``，不抛异常。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from agent_runtime.framework.config import Settings
from agent_runtime.framework.models import Observation, ToolSpec
from agent_runtime.framework.tools import ToolContext
from agent_runtime.framework.workspace import (
    SandboxToolSource,
    Workspace,
    WorkspaceConfigError,
    WorkspaceToolSource,
    build_workspace_source,
)

TOKEN = "secret-sandbox-token"
TOOL_CASES = [
    ("terminal", {"command": "echo hi"}),
    ("file_editor", {"command": "view", "path": "a.txt"}),
    ("glob", {"pattern": "**/*.py"}),
    ("grep", {"pattern": "needle"}),
]


def sandbox_settings(url: str, **overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "workspace_tools_enabled": True,
        "workspace_sandbox_url": url,
        "workspace_sandbox_token": TOKEN,
    }
    base.update(overrides)
    return replace(Settings(), **base)


def make_workspace(
    tmp_path: Path,
    settings: Settings,
    *,
    user_id: int = 1,
    workspace_id: str = "w1",
    ensure: bool = True,
) -> Workspace:
    workspace = Workspace(tmp_path / "wsroot", user_id, workspace_id, settings)
    if ensure:
        workspace.ensure()
    return workspace


def make_ctx(
    workspace: Workspace | None,
    *,
    user_id: int | None = None,
    workspace_id: str | None = None,
    session_id: str = "s1",
) -> ToolContext:
    return ToolContext(
        token="bearer-token",
        tool_bridge_url="http://client",
        user_id=workspace.user_id if user_id is None and workspace else (user_id or 1),
        session_id=session_id,
        agent_name="test",
        workspace_id=(
            workspace.workspace_id
            if workspace_id is None and workspace is not None
            else workspace_id
        ),
        workspace=workspace,
    )


async def get_spec(source: Any, name: str) -> ToolSpec:
    specs = await source.list_specs(make_ctx(None))
    return next(spec for spec in specs if spec.name == name)


def unwrap_untrusted(text: str) -> str:
    """去掉统一不可信数据块的开闭标签与固定说明，返回正文。"""
    lines = text.splitlines()
    assert lines[0].startswith("<untrusted_data "), lines[0]
    assert lines[-1] == "</untrusted_data>", lines[-1]
    return "\n".join(lines[2:-1])


# ---------------------------------------------------------------------------
# 假 sandbox HTTP 服务
# ---------------------------------------------------------------------------


class _FakeSandboxServer(ThreadingHTTPServer):
    requests: list[dict[str, Any]]
    responder: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]


class _SandboxHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        try:
            body = json.loads(raw.decode("utf-8"))
        except UnicodeDecodeError, ValueError:
            body = None
        record = {
            "path": self.path,
            "token": self.headers.get("X-Sandbox-Token"),
            "content_type": self.headers.get("Content-Type"),
            "body": body,
        }
        self.server.requests.append(record)  # type: ignore[attr-defined]
        status, payload = self.server.responder(record)  # type: ignore[attr-defined]
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - 覆盖基类
        return


@pytest.fixture
def sandbox_server():
    server = _FakeSandboxServer(("127.0.0.1", 0), _SandboxHandler)
    server.requests = []
    server.responder = lambda record: (200, {"ok": True, "text": "ok", "data": {}})
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def sandbox_url(server: _FakeSandboxServer) -> str:
    return f"http://127.0.0.1:{server.server_port}"


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


async def test_settings_defaults_for_sandbox(monkeypatch):
    for name in (
        "AGENT_WORKSPACE_SANDBOX_URL",
        "AGENT_WORKSPACE_SANDBOX_TOKEN",
        "AGENT_WORKSPACE_SANDBOX_TIMEOUT",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings.from_env()
    assert settings.workspace_sandbox_url == ""
    assert settings.workspace_sandbox_token == ""
    assert settings.workspace_sandbox_timeout == 30


async def test_settings_reads_sandbox_env(monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE_SANDBOX_URL", "http://sandbox:8000")
    monkeypatch.setenv("AGENT_WORKSPACE_SANDBOX_TOKEN", TOKEN)
    monkeypatch.setenv("AGENT_WORKSPACE_SANDBOX_TIMEOUT", "45")
    settings = Settings.from_env()
    assert settings.workspace_sandbox_url == "http://sandbox:8000"
    assert settings.workspace_sandbox_token == TOKEN
    assert settings.workspace_sandbox_timeout == 45


async def test_settings_rejects_invalid_sandbox_timeout(monkeypatch):
    from agent_runtime.framework.config import ConfigError

    monkeypatch.setenv("AGENT_WORKSPACE_SANDBOX_TIMEOUT", "0")
    with pytest.raises(ConfigError, match="AGENT_WORKSPACE_SANDBOX_TIMEOUT"):
        Settings.from_env()


async def test_http_timeout_covers_terminal_timeout():
    settings = sandbox_settings(
        "http://sandbox:8000", workspace_sandbox_timeout=5, terminal_timeout=30
    )
    source = SandboxToolSource(settings)
    assert source.timeout > settings.terminal_timeout

    generous = sandbox_settings(
        "http://sandbox:8000", workspace_sandbox_timeout=120, terminal_timeout=30
    )
    assert SandboxToolSource(generous).timeout == 120


# ---------------------------------------------------------------------------
# 工具发现与选择
# ---------------------------------------------------------------------------


async def test_list_specs_match_local_implementation():
    settings = sandbox_settings("http://sandbox:8000")
    sandbox = build_workspace_source(settings, True)
    assert isinstance(sandbox, SandboxToolSource)
    local = WorkspaceToolSource(settings)
    ctx = make_ctx(None)

    sandbox_specs = await sandbox.list_specs(ctx)
    local_specs = await local.list_specs(ctx)
    assert [spec.model_dump() for spec in sandbox_specs] == [
        spec.model_dump() for spec in local_specs
    ]
    assert [spec.name for spec in sandbox_specs] == [
        "terminal",
        "file_editor",
        "glob",
        "grep",
    ]
    assert all(spec.source == "workspace" for spec in sandbox_specs)


async def test_build_source_selection_rules():
    disabled = sandbox_settings("", workspace_tools_enabled=False)
    assert build_workspace_source(disabled, True) is None
    assert build_workspace_source(disabled, False) is None

    enabled_agent_off = sandbox_settings("http://sandbox:8000")
    assert build_workspace_source(enabled_agent_off, False) is None

    missing_url = sandbox_settings("", workspace_tools_enabled=True)
    with pytest.raises(WorkspaceConfigError, match="AGENT_WORKSPACE_SANDBOX_URL"):
        build_workspace_source(missing_url, True)
    with pytest.raises(WorkspaceConfigError, match="AGENT_WORKSPACE_SANDBOX_URL"):
        SandboxToolSource(missing_url)

    selected = build_workspace_source(sandbox_settings("http://sandbox:8000"), True)
    assert isinstance(selected, SandboxToolSource)


async def test_create_app_fails_fast_when_enabled_without_url(monkeypatch):
    # app.py 属于第二阶段迁移；当前仓库未安装 Flask，第二阶段完成后此用例自然恢复执行。
    create_app = pytest.importorskip(
        "agent_runtime.app", reason="第二阶段迁移 app.py 后再验证启动 fail fast"
    ).create_app

    monkeypatch.setenv("AGENT_WORKSPACE_TOOLS_ENABLED", "true")
    monkeypatch.delenv("AGENT_WORKSPACE_SANDBOX_URL", raising=False)
    with pytest.raises(WorkspaceConfigError, match="AGENT_WORKSPACE_SANDBOX_URL"):
        create_app()


# ---------------------------------------------------------------------------
# 请求与响应契约
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("tool", "arguments"), TOOL_CASES)
async def test_execute_forwards_request_and_maps_response(
    sandbox_server, tmp_path, tool, arguments
):
    settings = sandbox_settings(sandbox_url(sandbox_server))
    source = build_workspace_source(settings, True)
    assert isinstance(source, SandboxToolSource)
    sandbox_server.responder = lambda record: (
        200,
        {
            "ok": True,
            "text": f"ran {record['path'].rsplit('/', 1)[-1]} {record['body']['arguments']}",
            "data": {"tool": record["path"].rsplit("/", 1)[-1]},
        },
    )
    # 故意不提前 ensure：调用前应创建工作区目录，供 volume-subpath 使用
    workspace = make_workspace(tmp_path, settings, ensure=False)

    observation = await source.execute(await get_spec(source, tool), arguments, make_ctx(workspace))

    assert observation.ok is True
    assert observation.data == {"tool": tool}
    assert tool in observation.text
    # 只读/命令结果按工具来源封装为不可信数据。
    assert observation.source == tool
    assert observation.trust == "untrusted"
    assert observation.text.startswith(f'<untrusted_data source="{tool}" trust="untrusted"')
    if tool == "file_editor":
        assert 'path="a.txt"' in observation.text
        assert unwrap_untrusted(observation.text).startswith("ran file_editor")
    assert workspace.path.is_dir()

    assert len(sandbox_server.requests) == 1
    request = sandbox_server.requests[0]
    assert request["path"] == f"/v1/tools/{tool}"
    assert request["token"] == TOKEN
    assert request["content_type"] == "application/json"
    assert request["body"] == {
        "user_id": 1,
        "session_id": "s1",
        "workspace_id": "w1",
        "arguments": arguments,
    }


async def test_execute_maps_ok_false_without_raising(sandbox_server, tmp_path):
    settings = sandbox_settings(sandbox_url(sandbox_server))
    source = build_workspace_source(settings, True)
    assert isinstance(source, SandboxToolSource)
    sandbox_server.responder = lambda record: (200, {"ok": False, "text": "命令失败"})
    workspace = make_workspace(tmp_path, settings)

    observation = await source.execute(
        await get_spec(source, "terminal"), {"command": "false"}, make_ctx(workspace)
    )

    assert observation.ok is False
    assert observation.text == "命令失败"
    assert observation.data is None
    # 错误文本保持 sandbox 原文，不封装、不标记为可信。
    assert observation.source is None
    assert observation.trust == "unknown"
    assert not observation.text.startswith("<untrusted_data")


@pytest.mark.parametrize(
    "command,arguments",
    [
        ("create", {"command": "create", "path": "a.txt", "file_text": "x"}),
        (
            "str_replace",
            {"command": "str_replace", "path": "a.txt", "old_str": "x", "new_str": "y"},
        ),
        ("insert", {"command": "insert", "path": "a.txt", "insert_line": 0, "new_str": "y"}),
    ],
)
async def test_execute_file_write_confirmation_is_trusted(
    sandbox_server, tmp_path, command, arguments
):
    settings = sandbox_settings(sandbox_url(sandbox_server))
    source = build_workspace_source(settings, True)
    assert isinstance(source, SandboxToolSource)
    sandbox_server.responder = lambda record: (
        200,
        {"ok": True, "text": f"已写入 a.txt（{command}）", "data": {"path": "a.txt"}},
    )
    workspace = make_workspace(tmp_path, settings)

    observation = await source.execute(
        await get_spec(source, "file_editor"), arguments, make_ctx(workspace)
    )

    assert observation.ok is True
    assert observation.source == "file_editor"
    assert observation.trust == "trusted"
    assert not observation.text.startswith("<untrusted_data")
    assert observation.text == f"已写入 a.txt（{command}）"
    assert observation.data == {"path": "a.txt"}


async def test_execute_does_not_require_network_for_specs():
    settings = sandbox_settings("http://127.0.0.1:1")
    source = build_workspace_source(settings, True)
    assert isinstance(source, SandboxToolSource)
    assert {spec.name for spec in await source.list_specs(make_ctx(None))} == {
        "terminal",
        "file_editor",
        "glob",
        "grep",
    }


# ---------------------------------------------------------------------------
# 错误映射
# ---------------------------------------------------------------------------


async def test_execute_http_401_is_observation_and_hides_token(sandbox_server, tmp_path):
    settings = sandbox_settings(sandbox_url(sandbox_server))
    source = build_workspace_source(settings, True)
    assert isinstance(source, SandboxToolSource)
    sandbox_server.responder = lambda record: (401, {"ok": False, "text": "denied"})
    workspace = make_workspace(tmp_path, settings)

    observation = await source.execute(
        await get_spec(source, "terminal"), {"command": "echo secret-command"}, make_ctx(workspace)
    )

    assert observation.ok is False
    assert "401" in observation.text
    assert TOKEN not in observation.text
    assert "secret-command" not in observation.text


async def test_execute_http_error_includes_readable_detail(sandbox_server, tmp_path):
    settings = sandbox_settings(sandbox_url(sandbox_server))
    source = build_workspace_source(settings, True)
    assert isinstance(source, SandboxToolSource)
    sandbox_server.responder = lambda record: (
        400,
        {"ok": False, "text": "arguments 缺少 command"},
    )
    workspace = make_workspace(tmp_path, settings)

    observation = await source.execute(
        await get_spec(source, "terminal"), {"command": ""}, make_ctx(workspace)
    )

    assert observation.ok is False
    assert "400" in observation.text
    assert "缺少 command" in observation.text


async def test_execute_network_error_is_observation(tmp_path):
    settings = sandbox_settings("http://sandbox.invalid:8000")
    workspace = make_workspace(tmp_path, settings)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = SandboxToolSource(settings, client=client)
        observation = await source.execute(
            await get_spec(source, "glob"), {"pattern": "*"}, make_ctx(workspace)
        )

    assert observation.ok is False
    assert "不可达" in observation.text


async def test_execute_timeout_is_observation(tmp_path):
    settings = sandbox_settings("http://sandbox.invalid:8000")
    workspace = make_workspace(tmp_path, settings)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = SandboxToolSource(settings, client=client)
        observation = await source.execute(
            await get_spec(source, "grep"), {"pattern": "x"}, make_ctx(workspace)
        )

    assert observation.ok is False
    assert "超时" in observation.text


@pytest.mark.parametrize(
    "raw",
    [
        b"not-json",
        b"[]",
        b'{"ok": "yes", "text": "x"}',
        b'{"ok": true}',
    ],
)
async def test_execute_invalid_response_is_observation(tmp_path, raw):
    settings = sandbox_settings("http://sandbox.invalid:8000")
    workspace = make_workspace(tmp_path, settings)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=raw)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = SandboxToolSource(settings, client=client)
        observation = await source.execute(
            await get_spec(source, "terminal"), {"command": "echo hi"}, make_ctx(workspace)
        )

    assert observation.ok is False
    assert "sandbox" in observation.text


async def test_execute_unexpected_error_never_escapes(tmp_path):
    settings = sandbox_settings("http://sandbox.invalid:8000")
    workspace = make_workspace(tmp_path, settings)

    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("unexpected")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = SandboxToolSource(settings, client=client)
        observation = await source.execute(
            await get_spec(source, "terminal"), {"command": "echo hi"}, make_ctx(workspace)
        )

    assert observation.ok is False
    assert "RuntimeError" in observation.text


# ---------------------------------------------------------------------------
# 上下文校验
# ---------------------------------------------------------------------------


async def test_execute_requires_workspace_and_matching_scope(tmp_path):
    settings = sandbox_settings("http://sandbox.invalid:8000")
    source = SandboxToolSource(settings)
    spec = await get_spec(source, "terminal")

    observation = await source.execute(spec, {"command": "echo hi"}, make_ctx(None))
    assert observation.ok is False
    assert "工作区" in observation.text

    workspace = make_workspace(tmp_path, settings, workspace_id="w1")
    observation = await source.execute(
        spec, {"command": "echo hi"}, make_ctx(workspace, workspace_id="w2")
    )
    assert observation.ok is False
    assert "不匹配" in observation.text

    observation = await source.execute(spec, {"command": "echo hi"}, make_ctx(workspace, user_id=2))
    assert observation.ok is False
    assert "不匹配" in observation.text


async def test_same_workspace_reuses_payload_and_path(tmp_path):
    """同一工作区的不同会话共享目录，且 payload 的 workspace_id 一致。"""
    settings = sandbox_settings("http://sandbox.invalid:8000")
    source = SandboxToolSource(settings)
    spec = await get_spec(source, "glob")

    ws_a = make_workspace(tmp_path, settings, workspace_id="shared")
    ws_b = make_workspace(tmp_path, settings, workspace_id="shared")
    assert ws_a.path == ws_b.path

    seen: list[dict[str, Any]] = []

    async def fake_post(tool, payload):
        seen.append(payload)
        return Observation(ok=True, text="ok")

    source._post = fake_post  # type: ignore[method-assign]
    for ws, sid in ((ws_a, "s1"), (ws_b, "s2")):
        observation = await source.execute(spec, {"pattern": "*"}, make_ctx(ws, session_id=sid))
        assert observation.ok is True
    assert [entry["workspace_id"] for entry in seen] == ["shared", "shared"]
    assert [entry["session_id"] for entry in seen] == ["s1", "s2"]


async def test_different_workspaces_use_distinct_paths(tmp_path):
    settings = sandbox_settings("http://sandbox.invalid:8000")
    ws_a = make_workspace(tmp_path, settings, workspace_id="w1")
    ws_b = make_workspace(tmp_path, settings, workspace_id="w2")
    assert ws_a.path != ws_b.path
    ws_a.write_text("only-a.txt", "a")
    assert not (ws_b.path / "only-a.txt").exists()


async def test_execute_rejects_unknown_tool_and_non_object_arguments(tmp_path):
    settings = sandbox_settings("http://sandbox.invalid:8000")
    source = SandboxToolSource(settings)
    workspace = make_workspace(tmp_path, settings)
    ctx = make_ctx(workspace)

    unknown = ToolSpec(name="run_anything", description="x")
    assert (await source.execute(unknown, {}, ctx)).ok is False
    assert (
        await source.execute(await get_spec(source, "terminal"), ["not", "dict"], ctx)
    ).ok is False
