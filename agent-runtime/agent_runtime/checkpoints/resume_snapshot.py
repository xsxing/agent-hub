"""通过 Tool Bridge 快照/恢复本会话涉及的简历。

简历正文在 Hub Server；agent-runtime 只能经 Tool Bridge 的简历工具读写。
快照按标题恢复（``save_resume`` 是标题级 upsert），因此恢复后 id 可能变化。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

CallTool = Callable[[str, dict[str, Any], str, str], Awaitable[tuple[bool, Any]]]


async def collect_resumes(
    call_tool: CallTool,
    token: str,
    tool_bridge_url: str,
    *,
    resume_ids: Iterable[int] | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """收集需要写入 checkpoint 的简历快照。"""
    ids = list(resume_ids) if resume_ids is not None else None
    if ids is None:
        ok, listed = await call_tool("list_resumes", {"limit": limit}, token, tool_bridge_url)
        if not ok or not isinstance(listed, list):
            return []
        ids = [
            item["id"]
            for item in listed
            if isinstance(item, dict) and isinstance(item.get("id"), int)
        ]

    snapshots: list[dict[str, Any]] = []
    for resume_id in ids:
        ok, data = await call_tool("get_resume", {"resume_id": resume_id}, token, tool_bridge_url)
        if ok and isinstance(data, dict) and isinstance(data.get("title"), str):
            snapshots.append(
                {
                    "id": resume_id,
                    "title": data["title"],
                    "content": data.get("content", ""),
                }
            )
    return snapshots


async def restore_resumes(
    call_tool: CallTool,
    token: str,
    tool_bridge_url: str,
    *,
    snapshots: Iterable[dict[str, Any]],
    created_ids: Iterable[int] = (),
) -> dict[str, int]:
    """先删除本会话在 checkpoint 之后新建的简历，再按标题恢复快照。"""
    deleted = 0
    for resume_id in created_ids:
        ok, _ = await call_tool("delete_resume", {"resume_id": resume_id}, token, tool_bridge_url)
        if ok:
            deleted += 1

    restored = 0
    for snapshot in snapshots:
        title = snapshot.get("title")
        content = snapshot.get("content")
        if not isinstance(title, str) or not isinstance(content, str):
            continue
        ok, _ = await call_tool(
            "save_resume",
            {"title": title, "content": content},
            token,
            tool_bridge_url,
        )
        if ok:
            restored += 1
    return {"deleted": deleted, "restored": restored}
