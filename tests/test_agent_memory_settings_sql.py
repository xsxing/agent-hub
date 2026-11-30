"""Memory 总开关的 SQL 存储。"""

from agent_runtime.extensions import build_engine
from agent_runtime.memory.store import SqlMemorySettingsStore


async def test_sql_settings_roundtrip(agent_database_url):
    engine, factory = build_engine(agent_database_url)
    try:
        store = SqlMemorySettingsStore(factory)
        initial = await store.get(42)
        assert initial.enabled is True

        disabled = await store.set_enabled(42, False)
        assert disabled.enabled is False
        assert (await store.get(42)).enabled is False

        enabled = await store.set_enabled(42, True)
        assert enabled.enabled is True
    finally:
        await engine.dispose()
