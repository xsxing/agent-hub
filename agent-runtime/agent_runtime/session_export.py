"""会话导出：Markdown / JSON 构建与渲染。

导出面向 viewer 及以上权限（只读与会者可导出）。内容包含会话元数据、
user/assistant 消息（可选思考内容、结构化输出、当前用户反馈、引用来源）
以及工具步骤 / 事件摘要；所有文本在输出前复用 ``redact_secrets`` 脱敏，
工具参数只保留脱敏截断后的摘要，不包含审批令牌或内部加密字段。
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .citations import attach_citations, load_citation_batches
from .context.summary import redact_secrets
from .feedback import feedback_map
from .models import AgentEvent, ChatSession, Message
from .session_text import fallback_session_title, sanitize_plain_text

EXPORT_FORMATS = ("md", "json")
_EVENT_KINDS = (
    "tool_call",
    "tool_result",
    "approval_requested",
    "approval_resolved",
    "error",
    "handoff",
)
_SUMMARY_LIMIT = 300


def safe_export_filename(agent: str, session_id: str, fmt: str) -> str:
    """生成仅含安全字符的下载文件名，避免响应头注入与路径分隔符。"""
    safe_agent = re.sub(r"[^A-Za-z0-9._-]+", "-", str(agent or "")).strip("-._")[:32]
    safe_agent = safe_agent or "agent"
    short_id = re.sub(r"[^A-Za-z0-9]+", "", str(session_id or ""))[:8] or "session"
    extension = "md" if fmt == "md" else "json"
    return f"agent-hub-{safe_agent}-{short_id}.{extension}"


def _json_summary(value: Any, limit: int = _SUMMARY_LIMIT) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    except TypeError, ValueError:
        text = str(value)
    return sanitize_plain_text(text, max_chars=limit).strip()


def _redact_json(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [_redact_json(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_json(item) for key, item in value.items()}
    return value


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _summarize_event(row: AgentEvent) -> dict[str, Any] | None:
    payload = row.payload if isinstance(row.payload, dict) else {}
    kind = row.kind
    if kind not in _EVENT_KINDS:
        return None
    item: dict[str, Any] = {"kind": kind, "created_at": _iso(row.created_at)}
    if kind == "tool_call":
        item["tool_name"] = sanitize_plain_text(payload.get("tool_name"), max_chars=120)
        if "arguments" in payload:
            item["arguments_summary"] = _json_summary(payload.get("arguments"))
    elif kind == "tool_result":
        item["tool_name"] = sanitize_plain_text(payload.get("tool_name"), max_chars=120)
        item["ok"] = bool(payload.get("ok"))
        trust = payload.get("trust")
        if isinstance(trust, str) and trust:
            item["trust"] = trust
        source = payload.get("source")
        if isinstance(source, str) and source:
            item["source"] = source
        duration = payload.get("duration_ms")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool):
            item["duration_ms"] = round(float(duration), 3)
        if payload.get("text") is not None:
            item["summary"] = sanitize_plain_text(
                payload.get("text"), max_chars=_SUMMARY_LIMIT
            ).strip()
    elif kind == "approval_requested":
        item["tool"] = sanitize_plain_text(payload.get("tool"), max_chars=120)
        if "arguments_summary" in payload:
            item["arguments_summary"] = _json_summary(payload.get("arguments_summary"))
    elif kind == "approval_resolved":
        item["tool"] = sanitize_plain_text(payload.get("tool"), max_chars=120)
        item["decision"] = sanitize_plain_text(payload.get("decision"), max_chars=40)
        reason = sanitize_plain_text(payload.get("reason"), max_chars=_SUMMARY_LIMIT).strip()
        if reason:
            item["reason"] = reason
    elif kind == "error":
        item["error_kind"] = sanitize_plain_text(payload.get("error_kind"), max_chars=80)
        item["message"] = sanitize_plain_text(
            payload.get("message"), max_chars=_SUMMARY_LIMIT
        ).strip()
    elif kind == "handoff":
        item["from_agent"] = sanitize_plain_text(payload.get("from_agent"), max_chars=80)
        item["to_agent"] = sanitize_plain_text(payload.get("to_agent"), max_chars=80)
        reason = sanitize_plain_text(payload.get("reason"), max_chars=_SUMMARY_LIMIT).strip()
        if reason:
            item["reason"] = reason
    return item


async def build_session_export(
    session: AsyncSession,
    *,
    session_id: str,
    user_id: int,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """读取会话并构建可序列化的导出数据（完整脱敏）。"""
    chat_row = await session.get(ChatSession, session_id)
    if chat_row is None:
        raise LookupError("会话不存在")
    rows = (
        await session.scalars(
            select(Message).where(Message.session_id == session_id).order_by(Message.id)
        )
    ).all()
    message_dicts = [row.as_dict() for row in rows]
    assistant_ids = [row["id"] for row in message_dicts if row["role"] == "assistant"]
    feedback = await feedback_map(session, user_id=user_id, message_ids=assistant_ids)
    batches = await load_citation_batches(session, session_id)
    citations_map = attach_citations(message_dicts, batches)

    first_user = next(
        (row["content"] for row in message_dicts if row["role"] == "user"),
        None,
    )
    stored_title = sanitize_plain_text(chat_row.title, max_chars=200).strip()
    title = (
        stored_title
        or sanitize_plain_text(fallback_session_title(first_user), max_chars=200).strip()
    )

    messages: list[dict[str, Any]] = []
    for row in message_dicts:
        role = row["role"]
        if role not in ("user", "assistant"):
            continue
        item: dict[str, Any] = {
            "role": role,
            "content": sanitize_plain_text(row.get("content")),
            "created_at": _iso(row.get("created_at")),
        }
        reasoning = sanitize_plain_text(row.get("reasoning")).strip()
        if reasoning:
            item["reasoning"] = reasoning
        structured = row.get("structured_output")
        if structured is not None:
            item["structured_output"] = _redact_json(structured)
        feedback_item = feedback.get(row["id"]) if role == "assistant" else None
        if feedback_item:
            comment = sanitize_plain_text(feedback_item.get("comment")).strip()
            item["feedback"] = {
                "rating": feedback_item.get("rating"),
                "comment": comment or None,
            }
        citations = citations_map.get(row["id"]) if role == "assistant" else None
        if citations:
            item["citations"] = citations
        messages.append(item)

    events: list[dict[str, Any]] = []
    event_rows = (
        await session.scalars(
            select(AgentEvent).where(AgentEvent.session_id == session_id).order_by(AgentEvent.id)
        )
    ).all()
    for event_row in event_rows:
        summary = _summarize_event(event_row)
        if summary is not None:
            events.append(summary)
    for row in message_dicts:
        if row["role"] != "tool":
            continue
        events.append(
            {
                "kind": "tool_message",
                "created_at": _iso(row.get("created_at")),
                "summary": sanitize_plain_text(
                    row.get("content"), max_chars=_SUMMARY_LIMIT
                ).strip(),
            }
        )

    return {
        "session": {
            "session_id": chat_row.session_id,
            "agent": chat_row.kind,
            "workspace_id": chat_row.workspace_id,
            "title": title,
            "created_at": _iso(chat_row.created_at),
            "updated_at": _iso(chat_row.updated_at),
        },
        "exported_at": _iso(now or dt.datetime.now(dt.UTC)),
        "messages": messages,
        "events": events,
    }


def render_export_markdown(data: dict[str, Any]) -> str:
    """把导出数据渲染为 Markdown（标题、元数据、消息、来源、事件摘要）。"""
    meta = data.get("session") or {}
    lines: list[str] = [f"# {meta.get('title') or '会话导出'}", "", "## 会话信息", ""]
    lines.extend(
        [
            f"- 会话 ID：{meta.get('session_id') or ''}",
            f"- Agent：{meta.get('agent') or ''}",
            f"- 工作区：{meta.get('workspace_id') or ''}",
            f"- 创建时间：{meta.get('created_at') or ''}",
            f"- 更新时间：{meta.get('updated_at') or ''}",
            f"- 导出时间：{data.get('exported_at') or ''}",
            "",
        ]
    )
    for message in data.get("messages") or []:
        label = "用户" if message.get("role") == "user" else "助手"
        lines.extend([f"## {label}", "", str(message.get("content") or ""), ""])
        reasoning = message.get("reasoning")
        if reasoning:
            lines.extend(["### 思考过程", ""])
            lines.extend(f"> {line}" if line else ">" for line in reasoning.splitlines())
            lines.append("")
        structured = message.get("structured_output")
        if structured is not None:
            lines.extend(
                [
                    "### 结构化输出",
                    "",
                    "```json",
                    json.dumps(structured, ensure_ascii=False, indent=2),
                    "```",
                    "",
                ]
            )
        feedback = message.get("feedback")
        if feedback:
            lines.extend(
                [
                    "### 反馈",
                    "",
                    f"- 评分：{feedback.get('rating') or ''}",
                    f"- 备注：{feedback.get('comment') or '（无）'}",
                    "",
                ]
            )
        citations = message.get("citations")
        if citations:
            lines.extend(["### 参考来源", ""])
            for citation in citations:
                lines.append(_citation_markdown(citation))
            lines.append("")
    events = data.get("events") or []
    if events:
        lines.extend(["## 工具与事件", ""])
        for event in events:
            lines.append(_event_markdown(event))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _citation_markdown(citation: dict[str, Any]) -> str:
    filename = citation.get("filename") or "未命名来源"
    heading = citation.get("heading_path") or ""
    heading_part = f" §{heading}" if heading else ""
    details: list[str] = []
    if citation.get("seq") is not None:
        details.append(f"片段 {citation.get('seq')}")
    score = citation.get("score")
    if isinstance(score, (int, float)) and not isinstance(score, bool):
        details.append(f"相关度 {score:.2f}")
    suffix = f"（{'，'.join(details)}）" if details else ""
    body = str(citation.get("content") or "")
    quoted = "\n".join(f"   > {line}" if line else "   >" for line in body.splitlines())
    return f"{citation.get('index')}. 《{filename}》{heading_part}{suffix}\n{quoted}"


def _event_markdown(event: dict[str, Any]) -> str:
    stamp = event.get("created_at") or ""
    kind = event.get("kind") or "event"
    prefix = f"- {stamp} "
    if kind == "tool_call":
        args = event.get("arguments_summary")
        suffix = f"：{args}" if args else ""
        return f"{prefix}工具调用 `{event.get('tool_name') or ''}`{suffix}"
    if kind == "tool_result":
        status = "成功" if event.get("ok") else "失败"
        extras = [status]
        if event.get("source"):
            extras.append(f"来源 {event['source']}")
        if event.get("trust"):
            extras.append(f"信任 {event['trust']}")
        if event.get("duration_ms") is not None:
            extras.append(f"耗时 {event['duration_ms']} ms")
        suffix = f"：{event['summary']}" if event.get("summary") else ""
        return f"{prefix}工具结果 `{event.get('tool_name') or ''}`（{'，'.join(extras)}）{suffix}"
    if kind == "approval_requested":
        args = event.get("arguments_summary")
        suffix = f"：{args}" if args else ""
        return f"{prefix}审批请求 `{event.get('tool') or ''}`{suffix}"
    if kind == "approval_resolved":
        reason = f"（原因：{event['reason']}）" if event.get("reason") else ""
        return (
            f"{prefix}审批结果 `{event.get('tool') or ''}`：{event.get('decision') or ''}{reason}"
        )
    if kind == "error":
        return f"{prefix}错误 `{event.get('error_kind') or ''}`：{event.get('message') or ''}"
    if kind == "handoff":
        reason = f"：{event['reason']}" if event.get("reason") else ""
        return (
            f"{prefix}转交 {event.get('from_agent') or ''} → {event.get('to_agent') or ''}{reason}"
        )
    if kind == "tool_message":
        suffix = f"：{event['summary']}" if event.get("summary") else ""
        return f"{prefix}工具消息{suffix}"
    return f"{prefix}{kind}"


def render_export_json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)
