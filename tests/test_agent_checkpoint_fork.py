"""LangGraph checkpoint 状态复制。"""

from typing import Annotated, TypedDict

from agent_runtime.checkpoints.fork import fork_checkpoint
from agent_runtime.graph_persistence import GraphPersistence
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages


class _State(TypedDict):
    messages: Annotated[list, add_messages]
    summary: str


def _node(state: _State) -> dict:
    return {"messages": [AIMessage(content="answer")], "summary": "kept"}


async def test_fork_copies_full_state(agent_database_url):
    async with GraphPersistence(agent_database_url) as graph_persistence:
        await graph_persistence.setup()
        builder = StateGraph(_State)
        builder.add_node("node", _node)
        builder.add_edge(START, "node")
        builder.add_edge("node", END)
        graph = builder.compile(checkpointer=graph_persistence.saver)

        source_config = {"configurable": {"thread_id": "source-thread"}}
        await graph.ainvoke(
            {"messages": [HumanMessage(content="question")], "summary": ""},
            source_config,
        )
        snapshot = await graph.aget_state(source_config)
        source_checkpoint_id = snapshot.config["configurable"]["checkpoint_id"]

        forked = await fork_checkpoint(
            graph_persistence.saver,
            source_thread_id="source-thread",
            source_checkpoint_id=source_checkpoint_id,
            target_thread_id="target-thread",
        )
        assert forked is True

        target = await graph.aget_state({"configurable": {"thread_id": "target-thread"}})
        contents = [message.content for message in target.values["messages"]]
        assert contents == ["question", "answer"]
        assert target.values["summary"] == "kept"
