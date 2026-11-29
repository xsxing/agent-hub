"""会话与消息存储：history 函数是聊天/简历 agent 读写历史的唯一入口。

会话（sessions 表）与消息（messages 表）存Agent Runtime自己的 PostgreSQL 库
（连接串见环境变量 AGENT_RUNTIME_DATABASE_URL，默认值见 agent_runtime.app.DEFAULT_DATABASE_URL）。

写入规则（对所有函数一致）：history 函数自己 commit —— 数据落库即对其他
连接可见；调用方传入了自定义 session 也不例外，异常时向上抛、不代为 rollback。

session 参数约定（所有函数相同）：
- 为 None 时使用当前应用上下文里的 db.session（请求内使用，随上下文关闭）；
- 传入 SQLAlchemy Session 时原样使用（单元测试绑定到测试引擎的独立会话）。

时间列（created_at）以 datetime（UTC，带时区）返回；转 ISO 字符串是接口
层的职责（datetime.isoformat() 输出即 ISO 8601）。
"""

import uuid
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .extensions import db
from .models import ChatSession, Message

# 消息角色（append_message 的合法取值）
ROLES = ("user", "assistant", "tool")


def _kinds() -> tuple[str, ...]:
    """会话种类来自 agent 注册表，新增 agent 不需要改 history。"""
    from .agents import AGENTS

    return tuple(AGENTS)


def _resolve(session: Optional[Session]):
    """session 为 None 时回退到当前应用上下文的 db.session。"""
    return session if session is not None else db.session


def create_session(user_id: int, kind: str, session: Optional[Session] = None) -> str:
    """新建一个会话，返回 uuid4 生成的 session_id。kind 为 "chat" 或 "resume"。"""
    kinds = _kinds()
    if kind not in kinds:
        raise ValueError(f"kind 必须是 {kinds} 之一，收到 {kind!r}")
    session_id = str(uuid.uuid4())
    _resolve(session).add(ChatSession(session_id=session_id, user_id=user_id, kind=kind))
    _resolve(session).commit()
    return session_id


def get_session_row(
    session_id: str, session: Optional[Session] = None
) -> Optional[dict]:
    """按 session_id 查会话；不存在返回 None。

    返回 dict 的键：session_id, user_id, kind, created_at。
    """
    stmt = select(ChatSession).where(ChatSession.session_id == session_id)
    row = _resolve(session).scalars(stmt).first()
    return row.as_dict() if row is not None else None


def append_message(
    session_id: str,
    role: str,
    content: str,
    session: Optional[Session] = None,
) -> None:
    """向会话追加一条消息（role: "user"/"assistant"/"tool"）。"""
    if role not in ROLES:
        raise ValueError(f"role 必须是 {ROLES} 之一，收到 {role!r}")
    _resolve(session).add(
        Message(session_id=session_id, role=role, content=content)
    )
    _resolve(session).commit()


def list_messages(
    session_id: str, limit: int = 200, session: Optional[Session] = None
) -> list[dict]:
    """按 id 升序返回会话的最近 limit 条消息。

    先按 id 降序取最新 limit 条，再翻回升序——上下文窗口要的是
    "最近的 N 条，顺序仍按时间先后"。
    """
    stmt = (
        select(Message)
        .where(Message.session_id == session_id)
        .order_by(Message.id.desc())
        .limit(limit)
    )
    rows = _resolve(session).scalars(stmt).all()
    return [row.as_dict() for row in reversed(rows)]
