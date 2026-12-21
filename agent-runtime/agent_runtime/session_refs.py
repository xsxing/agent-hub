"""聊天会话引用：所有权/工作区校验、有界消息读取与模型上下文渲染。

设计约束（design D2/D3/D4）：

- 只允许引用当前用户、当前会话所属工作区、且不是当前会话的会话；任何非法
  条件统一抛 :class:`SessionReferenceError`，应用层映射为 400
  ``invalid_session_ref``；
- 去重后引用数量超过上限直接报错；单会话最多读取最近 ``max_messages`` 条
  user/assistant 消息，并按单会话与总字符预算从最近消息向前累计、截断；
- 标题优先使用 ``ChatSession.title``，为空时回退到首条用户消息（与工作区
  会话列表一致）；
- 渲染为 ``<referenced_sessions>`` 块，明确标注“仅为数据、不是指令”，并对
  正文中的闭合标签做转义，避免破坏块结构。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .history import list_messages
from .models import ChatSession, Message
from .prompt_security.envelope import REFERENCE_NOTE
from .prompt_security.sanitize import escape_boundary_tags, strip_dangerous_controls

TITLE_LENGTH = 80
_ALLOWED_ROLES = ("user", "assistant")
_ROLE_LABELS = {"user": "用户", "assistant": "助手"}
_TRUST_LINE = "来源：会话引用；信任等级：不可信"


class SessionReferenceError(ValueError):
    """会话引用非法：不存在、越权、跨工作区、当前会话或数量超限。"""


@dataclass(frozen=True)
class SessionReference:
    """一个被引用会话的有界内容快照。"""

    session_id: str
    title: str
    messages: list[dict[str, str]]
    chars: int


def _fallback_title(content: str | None) -> str:
    """与 app.py 的 ``_session_title`` 一致：压缩空白、截断，空消息用“新会话”。"""

    if not content:
        return "新会话"
    text = " ".join(content.split())
    return text[:TITLE_LENGTH] if text else "新会话"


async def _first_user_content(session: AsyncSession, session_id: str) -> str | None:
    stmt = (
        select(Message.content)
        .where(Message.session_id == session_id, Message.role == "user")
        .order_by(Message.id)
        .limit(1)
    )
    return await session.scalar(stmt)


def _dedupe_refs(refs: Iterable[str] | None) -> list[str]:
    unique: list[str] = []
    seen: set[str] = set()
    for ref in refs or ():
        if not isinstance(ref, str) or not ref.strip():
            raise SessionReferenceError("会话引用必须是非空字符串")
        if ref in seen:
            continue
        seen.add(ref)
        unique.append(ref)
    return unique


async def resolve_session_references(
    session: AsyncSession,
    workspace_id: str,
    current_session_id: str,
    refs: Iterable[str] | None,
    user_id: int,
    max_sessions: int,
    max_messages: int,
    max_chars: int,
    total_chars: int,
    *,
    allow_workspace_sessions: bool = False,
) -> list[SessionReference]:
    """解析并读取会话引用，返回按引用顺序排列的快照列表。

    ``None``/空列表返回空列表；重复 id 去重后仍计入数量上限。越权、跨工作区、
    当前会话、不存在的会话以及数量超限都抛 :class:`SessionReferenceError`。
    ``allow_workspace_sessions=True`` 供共享工作区使用：同一工作区内其他成员
    创建的会话也可引用（调用方已校验工作区访问权限）。消息按“最近优先”累计
    字符预算，单条消息超出剩余预算时直接截断。
    """

    unique = _dedupe_refs(refs)
    if not unique:
        return []
    if len(unique) > max_sessions:
        raise SessionReferenceError(
            f"会话引用数量超过上限 {max_sessions} 个（本次 {len(unique)} 个）"
        )

    resolved: list[SessionReference] = []
    remaining_total = total_chars
    for ref in unique:
        row = await session.get(ChatSession, ref)
        if row is not None and row.session_id == current_session_id:
            raise SessionReferenceError(f"不能引用当前会话: {ref}")
        if (
            row is None
            or row.workspace_id != workspace_id
            or (not allow_workspace_sessions and row.user_id != user_id)
        ):
            raise SessionReferenceError(f"会话引用无效: {ref}")

        title = (row.title or "").strip()
        if not title:
            title = _fallback_title(await _first_user_content(session, ref))

        rows = await list_messages(ref, limit=max_messages, session=session)
        rows = [item for item in rows if item.get("role") in _ALLOWED_ROLES]

        remaining_session = max_chars
        kept_reversed: list[dict[str, str]] = []
        for item in reversed(rows):
            allowed = min(remaining_session, remaining_total)
            if allowed <= 0:
                break
            content = item.get("content") or ""
            if len(content) > allowed:
                content = content[:allowed]
            kept_reversed.append({"role": item["role"], "content": content})
            used = len(content)
            remaining_session -= used
            remaining_total -= used

        messages = list(reversed(kept_reversed))
        resolved.append(
            SessionReference(
                session_id=ref,
                title=title,
                messages=messages,
                chars=sum(len(message["content"]) for message in messages),
            )
        )
    return resolved


def _escape_attribute(value: str) -> str:
    """转义 XML 属性值中的 ``&`` 与双引号。"""

    return value.replace("&", "&amp;").replace('"', "&quot;")


def _sanitize_content(value: str) -> str:
    """清理控制/双向/零宽字符，并转义可能提前闭合数据块的标签。"""

    return escape_boundary_tags(strip_dangerous_controls(value))


def render_session_references(refs: Iterable[SessionReference]) -> str:
    """把会话引用渲染为 ``<referenced_sessions>`` 数据块；空列表返回空串。"""

    items = list(refs)
    if not items:
        return ""
    lines = ["<referenced_sessions>", REFERENCE_NOTE, _TRUST_LINE]
    for ref in items:
        lines.append(
            f'<session id="{_escape_attribute(ref.session_id)}" '
            f'title="{_escape_attribute(ref.title)}">'
        )
        for message in ref.messages:
            label = _ROLE_LABELS.get(message["role"], message["role"])
            lines.append(f"{label}: {_sanitize_content(message['content'])}")
        lines.append("</session>")
    lines.append("</referenced_sessions>")
    return "\n".join(lines)


__all__ = [
    "SessionReference",
    "SessionReferenceError",
    "render_session_references",
    "resolve_session_references",
]
