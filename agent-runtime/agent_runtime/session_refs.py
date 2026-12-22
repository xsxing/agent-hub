"""聊天会话引用：所有权/工作区校验、有界消息读取与模型上下文渲染。

设计约束（design D2/D3/D4）：

- 只允许引用当前用户、当前会话所属工作区、且不是当前会话的会话；任何非法
  条件统一抛 :class:`SessionReferenceError`，应用层映射为 400
  ``invalid_session_ref``；
- 去重后引用数量超过上限直接报错；「最近对话」模式单会话最多读取最近
  ``max_messages`` 条 user/assistant 消息，自定义消息选择按指定消息 id 读取
  （不应用消息条数上限）；两种模式都按单会话与总字符预算从新到旧累计、截断，
  并在结果中标记 ``truncated`` 与估算的 ``tokens``；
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

from .context.tokens import estimate_tokens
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
    messages: list[dict[str, object]]
    chars: int
    tokens: int = 0
    truncated: bool = False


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


def _normalize_selected_ids(raw: object, ref: str) -> list[int]:
    if not isinstance(raw, list) or not raw:
        raise SessionReferenceError(f"会话引用消息选择不能为空: {ref}")
    normalized: list[int] = []
    seen: set[int] = set()
    for value in raw:
        if isinstance(value, bool) or not isinstance(value, int):
            raise SessionReferenceError("会话引用消息标识必须是整数")
        if value not in seen:
            seen.add(value)
            normalized.append(value)
    return sorted(normalized)


async def _selected_rows(
    session: AsyncSession, ref: str, selected_ids: list[int]
) -> list[dict[str, object]]:
    rows = (
        await session.scalars(
            select(Message)
            .where(Message.session_id == ref, Message.id.in_(selected_ids))
            .order_by(Message.id.asc())
        )
    ).all()
    by_id = {row.id: row for row in rows}
    result: list[dict[str, object]] = []
    for message_id in selected_ids:
        row = by_id.get(message_id)
        if row is None or row.role not in _ALLOWED_ROLES:
            raise SessionReferenceError(f"会话引用消息无效: {message_id}")
        result.append({"id": row.id, "role": row.role, "content": row.content})
    return result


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
    selected_messages: dict[str, list[int]] | None = None,
) -> list[SessionReference]:
    """解析并读取会话引用，返回按引用顺序排列的快照列表。

    ``None``/空列表返回空列表；重复 id 去重后仍计入数量上限。越权、跨工作区、
    当前会话、不存在的会话、消息选择非法以及数量超限都抛
    :class:`SessionReferenceError`。
    ``allow_workspace_sessions=True`` 供共享工作区使用：同一工作区内其他成员
    创建的会话也可引用（调用方已校验工作区访问权限）。消息按“最近优先”累计
    字符预算，单条消息超出剩余预算时直接截断。
    ``selected_messages`` 为自定义消息选择（session_id -> 消息 id 列表）；
    未提供该会话键时使用「最近对话」模式。
    """

    unique = _dedupe_refs(refs)
    if not unique:
        return []
    if len(unique) > max_sessions:
        raise SessionReferenceError(
            f"会话引用数量超过上限 {max_sessions} 个（本次 {len(unique)} 个）"
        )
    if selected_messages is not None and not isinstance(selected_messages, dict):
        raise SessionReferenceError("会话引用消息选择格式无效")
    if selected_messages:
        unknown = [key for key in selected_messages if key not in unique]
        if unknown:
            raise SessionReferenceError(f"会话引用消息选择包含未引用的会话: {unknown[0]}")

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

        truncated = False
        if selected_messages and ref in selected_messages:
            selected_ids = _normalize_selected_ids(selected_messages[ref], ref)
            items = await _selected_rows(session, ref, selected_ids)
        else:
            # 多取一条用于判断是否因 max_messages 截断
            rows = await list_messages(ref, limit=max_messages + 1, session=session)
            rows = [item for item in rows if item.get("role") in _ALLOWED_ROLES]
            if len(rows) > max_messages:
                rows = rows[-max_messages:]
                truncated = True
            items = [
                {
                    "id": item.get("id"),
                    "role": item["role"],
                    "content": item.get("content") or "",
                }
                for item in rows
            ]

        remaining_session = max_chars
        kept_reversed: list[dict[str, object]] = []
        for item in reversed(items):
            allowed = min(remaining_session, remaining_total)
            if allowed <= 0:
                truncated = True
                break
            content = _as_text(item.get("content"))
            if len(content) > allowed:
                content = content[:allowed]
                truncated = True
            kept = {
                "id": item.get("id"),
                "role": item["role"],
                "content": content,
            }
            kept_reversed.append(kept)
            used = len(content)
            remaining_session -= used
            remaining_total -= used

        messages = list(reversed(kept_reversed))
        used_chars = sum(len(_as_text(message["content"])) for message in messages)
        resolved.append(
            SessionReference(
                session_id=ref,
                title=title,
                messages=messages,
                chars=used_chars,
                tokens=sum(estimate_tokens(_as_text(message["content"])) for message in messages),
                truncated=truncated,
            )
        )
    return resolved


def _as_text(value: object) -> str:
    return value if isinstance(value, str) else ""


def serialize_session_references(refs: Iterable[SessionReference]) -> list[dict[str, object]]:
    """把解析结果转为预览/快照可用的 JSON 结构。"""
    return [
        {
            "session_id": ref.session_id,
            "title": ref.title,
            "messages": [
                {
                    "id": message.get("id"),
                    "role": message["role"],
                    "content": _as_text(message.get("content")),
                }
                for message in ref.messages
            ],
            "chars": ref.chars,
            "tokens": ref.tokens,
            "truncated": ref.truncated,
        }
        for ref in refs
    ]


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
            role = _as_text(message.get("role"))
            label = _ROLE_LABELS.get(role, role)
            lines.append(f"{label}: {_sanitize_content(_as_text(message.get('content')))}")
        lines.append("</session>")
    lines.append("</referenced_sessions>")
    return "\n".join(lines)


__all__ = [
    "SessionReference",
    "SessionReferenceError",
    "render_session_references",
    "resolve_session_references",
    "serialize_session_references",
]
