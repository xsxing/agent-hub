"""框架环境配置：默认值、布尔/整数解析与非法值 fail fast。"""

import pytest

from agent.framework.config import ConfigError, Settings


def _clear(monkeypatch):
    for name in (
        "AGENT_WORKSPACE_ROOT",
        "AGENT_WORKSPACE_TOOLS_ENABLED",
        "AGENT_MCP_DIRECT",
        "AGENT_RETENTION_DAYS",
        "AGENT_MAX_FILE_BYTES",
        "AGENT_MAX_WORKSPACE_BYTES",
        "AGENT_MAX_WORKSPACE_FILES",
        "AGENT_TERMINAL_TIMEOUT",
        "AGENT_TERMINAL_OUTPUT_LIMIT",
        "AGENT_TOOL_CACHE_TTL",
        "AGENT_MAX_DELEGATE_DEPTH",
        "AGENT_MAX_TOTAL_LLM_CALLS",
        "AGENT_MAX_HANDOFFS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_defaults(monkeypatch):
    _clear(monkeypatch)
    settings = Settings.from_env()
    assert settings.workspace_root == "/tmp/agent-hub-workspaces"
    assert settings.workspace_tools_enabled is False
    assert settings.mcp_direct is False
    assert settings.retention_days == 30
    assert settings.max_file_bytes == 1024 * 1024
    assert settings.max_workspace_bytes == 20 * 1024 * 1024
    assert settings.max_workspace_files == 1000
    assert settings.terminal_timeout == 30
    assert settings.terminal_output_limit == 64 * 1024
    assert settings.tool_cache_ttl == 60
    assert settings.max_delegate_depth == 2
    assert settings.max_total_llm_calls == 32
    assert settings.max_handoffs == 3


@pytest.mark.parametrize("raw, expected", [
    ("1", True), ("true", True), ("TRUE", True), ("yes", True), ("on", True),
    ("0", False), ("false", False), ("no", False), ("off", False),
])
def test_boolean_parsing(monkeypatch, raw, expected):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_WORKSPACE_TOOLS_ENABLED", raw)
    assert Settings.from_env().workspace_tools_enabled is expected


def test_invalid_boolean(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_MCP_DIRECT", "maybe")
    with pytest.raises(ConfigError, match="AGENT_MCP_DIRECT"):
        Settings.from_env()


def test_invalid_integer(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_RETENTION_DAYS", "thirty")
    with pytest.raises(ConfigError, match="AGENT_RETENTION_DAYS"):
        Settings.from_env()


def test_non_positive_integer(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_TERMINAL_TIMEOUT", "0")
    with pytest.raises(ConfigError, match="AGENT_TERMINAL_TIMEOUT"):
        Settings.from_env()


def test_custom_values(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", "/data/ws")
    monkeypatch.setenv("AGENT_WORKSPACE_TOOLS_ENABLED", "true")
    monkeypatch.setenv("AGENT_MCP_DIRECT", "1")
    monkeypatch.setenv("AGENT_RETENTION_DAYS", "7")
    monkeypatch.setenv("AGENT_MAX_TOTAL_LLM_CALLS", "64")
    settings = Settings.from_env()
    assert settings.workspace_root == "/data/ws"
    assert settings.workspace_tools_enabled is True
    assert settings.mcp_direct is True
    assert settings.retention_days == 7
    assert settings.max_total_llm_calls == 64


def test_blank_values_fall_back_to_defaults(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", "   ")
    monkeypatch.setenv("AGENT_RETENTION_DAYS", "  ")
    settings = Settings.from_env()
    assert settings.workspace_root == "/tmp/agent-hub-workspaces"
    assert settings.retention_days == 30
