"""LangGraph checkpointer/store 与现有 Postgres 的共存测试。"""

from agent_runtime.graph_persistence import GraphPersistence, langgraph_dsn


def test_langgraph_dsn_conversion():
    assert (
        langgraph_dsn("postgresql+asyncpg://u:p@127.0.0.1:5432/db")
        == "postgresql://u:p@127.0.0.1:5432/db"
    )
    assert langgraph_dsn("postgresql://u:p@db/db") == "postgresql://u:p@db/db"


async def test_setup_and_store_roundtrip(agent_database_url):
    async with GraphPersistence(agent_database_url) as graph:
        assert graph.saver is not None and graph.store is not None
        await graph.setup()

        await graph.store.aput(("user-1", "memories"), "m1", {"content": "偏好简洁"})
        item = await graph.store.aget(("user-1", "memories"), "m1")
        assert item is not None
        assert item.value["content"] == "偏好简洁"
