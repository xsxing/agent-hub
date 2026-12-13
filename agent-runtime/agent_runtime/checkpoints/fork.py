"""从 LangGraph checkpoint 复制完整图状态到新 thread。

回退时不再用业务消息重建图状态：读取目标 checkpoint 的 channel_values，
生成新的 checkpoint id 写入新 thread，下一次运行从该状态继续。
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
)


async def fork_checkpoint(
    checkpointer: BaseCheckpointSaver,
    *,
    source_thread_id: str,
    source_checkpoint_id: str,
    target_thread_id: str,
) -> bool:
    """把 source checkpoint 的完整状态复制到 target thread。"""
    if not source_thread_id or not source_checkpoint_id or not target_thread_id:
        return False

    source_config: RunnableConfig = {
        "configurable": {
            "thread_id": source_thread_id,
            "checkpoint_id": source_checkpoint_id,
        }
    }
    source = await checkpointer.aget_tuple(source_config)
    if source is None:
        return False

    checkpoint = cast(Checkpoint, dict(source.checkpoint))
    checkpoint["id"] = str(uuid.uuid4())
    checkpoint["ts"] = dt.datetime.now(dt.UTC).isoformat()
    target_config: RunnableConfig = {
        "configurable": {
            "thread_id": target_thread_id,
            "checkpoint_ns": "",
        }
    }
    versions = cast(ChannelVersions, checkpoint.get("channel_versions") or {})
    await checkpointer.aput(target_config, checkpoint, source.metadata, versions)
    return True
