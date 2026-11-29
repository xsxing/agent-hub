"""Tool Bridge CLI 凭据路径：新默认文件名 + 旧文件自动迁移 + env 覆盖。"""

from __future__ import annotations

from tool_bridge.call import _credentials_path


def test_default_credentials_path_uses_new_name(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TOOL_BRIDGE_CREDENTIALS", raising=False)
    path = _credentials_path()
    assert path == tmp_path / ".agent_hub_tool_bridge_credentials.json"
    assert not path.exists()


def test_legacy_credentials_file_is_migrated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TOOL_BRIDGE_CREDENTIALS", raising=False)
    legacy = tmp_path / ".agent_hub_credentials.json"
    legacy.write_text('{"access_token": "legacy"}', encoding="utf-8")
    path = _credentials_path()
    assert path == tmp_path / ".agent_hub_tool_bridge_credentials.json"
    assert path.exists()
    assert not legacy.exists()
    assert "legacy" in path.read_text(encoding="utf-8")


def test_env_override_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    override = tmp_path / "custom.json"
    monkeypatch.setenv("TOOL_BRIDGE_CREDENTIALS", str(override))
    assert _credentials_path() == override
