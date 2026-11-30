"""Memory 存储抽象与 LangGraph Store 实现。

设计约定（见 OpenSpec design D4）：

- memory 使用 LangGraph Store，namespace 固定为 ``(str(user_id), "memories")``；
- 用户总开关属于单例设置，放到同一 Store 的 ``(str(user_id), "settings")``；
- item value 为 JSON 友好结构，时间戳统一存 ISO 字符串；
- :class:`LangGraphMemoryStore` 只依赖 ``BaseStore`` 的 ``aput/aget/asearch/adelete``，
  因此生产环境用 ``AsyncPostgresStore``、测试用 ``InMemoryStore`` 行为一致。

本模块不写日志、不输出 memory 内容。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.store.postgres.aio import AsyncPostgresStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..models import AgentMemorySettings

MEMORY_KINDS = ("preference", "fact", "instruction")
MEMORY_STATUSES = ("active", "disabled")
DEFAULT_MEMORY_KIND = "fact"
DEFAULT_MEMORY_STATUS = "active"

MEMORIES_NAMESPACE = "memories"
SETTINGS_NAMESPACE = "settings"
_SETTINGS_KEY = "settings"


def memory_namespace(user_id: int | str) -> tuple[str, str]:
    """某个用户的 memory namespace。"""
    return (str(user_id), MEMORIES_NAMESPACE)


def settings_namespace(user_id: int | str) -> tuple[str, str]:
    """某个用户的 memory 设置 namespace。"""
    return (str(user_id), SETTINGS_NAMESPACE)


def new_memory_id() -> str:
    """生成 Store key，同时作为对外暴露的 memory id。"""
    return uuid.uuid4().hex


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _parse_datetime(value: Any, fallback: datetime) -> datetime:
    """解析 Store value 中的时间戳；无法解析时用 Item 的元数据兜底。"""
    if isinstance(value, datetime):
        return _as_utc(value)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return fallback
        return _as_utc(parsed)
    return fallback


def _iso(value: datetime) -> str:
    return _as_utc(value).isoformat()


def _clamp_confidence(value: Any) -> float:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return 0.0
    return min(1.0, max(0.0, confidence))


@dataclass(frozen=True)
class MemoryRecord:
    """一条用户 memory；``id`` 即 Store key。"""

    id: str
    kind: str
    content: str
    confidence: float
    status: str
    source_session_id: str | None
    source_run_id: str | None
    created_at: datetime
    updated_at: datetime

    def to_value(self) -> dict[str, Any]:
        """序列化为 Store value（只包含业务字段）。"""
        return {
            "kind": self.kind,
            "content": self.content,
            "confidence": self.confidence,
            "status": self.status,
            "source_session_id": self.source_session_id,
            "source_run_id": self.source_run_id,
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
        }

    def to_payload(self) -> dict[str, Any]:
        """API 响应结构（时间戳为 ISO 字符串）。"""
        payload = self.to_value()
        payload["id"] = self.id
        return payload

    @classmethod
    def from_item(cls, item: Any) -> MemoryRecord:
        """把 LangGraph ``Item`` / ``SearchItem`` 还原为记录。

        对历史脏数据做宽容归一化：未知 kind/status 回退默认值，避免单条坏数据
        导致整个列表接口失败。
        """
        value = dict(getattr(item, "value", None) or {})
        item_updated = getattr(item, "updated_at", None) or _utcnow()
        updated_at = _parse_datetime(value.get("updated_at"), item_updated)
        created_at = _parse_datetime(value.get("created_at"), updated_at)
        kind = value.get("kind")
        status = value.get("status")
        return cls(
            id=str(getattr(item, "key", "")),
            kind=kind if kind in MEMORY_KINDS else DEFAULT_MEMORY_KIND,
            content=str(value.get("content") or ""),
            confidence=_clamp_confidence(value.get("confidence")),
            status=status if status in MEMORY_STATUSES else DEFAULT_MEMORY_STATUS,
            source_session_id=_optional_str(value.get("source_session_id")),
            source_run_id=_optional_str(value.get("source_run_id")),
            created_at=created_at,
            updated_at=updated_at,
        )


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


# 模块级别别名：类内定义了 ``list`` 方法，避免注解里的 ``list`` 被解析为该函数。
MemoryRecordList = list[MemoryRecord]


@dataclass(frozen=True)
class MemorySettings:
    """用户级 memory 总开关。"""

    enabled: bool = True
    updated_at: datetime | None = None


@runtime_checkable
class MemoryStore(Protocol):
    """memory 存储协议；实现必须按用户隔离 namespace。"""

    async def list(
        self,
        user_id: int | str,
        *,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 1000,
        offset: int = 0,
    ) -> MemoryRecordList: ...

    async def get(self, user_id: int | str, memory_id: str) -> MemoryRecord | None: ...

    async def put(self, user_id: int | str, record: MemoryRecord) -> MemoryRecord: ...

    async def delete(self, user_id: int | str, memory_id: str) -> bool: ...

    async def search(
        self,
        user_id: int | str,
        query: str,
        *,
        status: str | None = None,
        limit: int = 20,
    ) -> MemoryRecordList: ...


@runtime_checkable
class MemorySettingsStore(Protocol):
    """用户总开关存储协议。"""

    async def get(self, user_id: int | str) -> MemorySettings: ...

    async def set_enabled(self, user_id: int | str, enabled: bool) -> MemorySettings: ...


class LangGraphMemoryStore:
    """基于 LangGraph ``BaseStore`` 的 memory 存储。

    生产使用 ``AsyncPostgresStore``（pgvector 索引由集成层配置），测试使用
    ``InMemoryStore``。所有操作都限定在调用方提供的 user namespace 内。
    """

    def __init__(self, store: BaseStore):
        self._store = store

    @property
    def raw(self) -> BaseStore:
        """底层 Store；供设置存储与集成层配置 embedding/index。"""
        return self._store

    async def list(
        self,
        user_id: int | str,
        *,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 1000,
        offset: int = 0,
    ) -> MemoryRecordList:
        filters: dict[str, Any] = {}
        if status is not None:
            filters["status"] = status
        if kind is not None:
            filters["kind"] = kind
        page_size = max(1, limit)
        skip = max(0, offset)
        # Store 的 offset 在未排序结果上语义不稳定；先多取再在服务层排序/分页。
        items = await self._store.asearch(
            memory_namespace(user_id),
            filter=filters or None,
            limit=page_size + skip,
            offset=0,
        )
        records = [MemoryRecord.from_item(item) for item in items]
        records = [record for record in records if self._matches(record, status=status, kind=kind)]
        records.sort(key=lambda record: (record.updated_at, record.id), reverse=True)
        return records[skip : skip + page_size]

    async def get(self, user_id: int | str, memory_id: str) -> MemoryRecord | None:
        item = await self._store.aget(memory_namespace(user_id), memory_id)
        return MemoryRecord.from_item(item) if item is not None else None

    async def put(self, user_id: int | str, record: MemoryRecord) -> MemoryRecord:
        await self._store.aput(
            memory_namespace(user_id),
            record.id,
            record.to_value(),
        )
        return record

    async def delete(self, user_id: int | str, memory_id: str) -> bool:
        existing = await self._store.aget(memory_namespace(user_id), memory_id)
        if existing is None:
            return False
        await self._store.adelete(memory_namespace(user_id), memory_id)
        return True

    async def search(
        self,
        user_id: int | str,
        query: str,
        *,
        status: str | None = None,
        limit: int = 20,
    ) -> MemoryRecordList:
        """按相关度检索；后端未配置向量索引时回退为更新时间排序。"""
        text = (query or "").strip()
        filters: dict[str, Any] = {"status": status} if status is not None else {}
        if not text:
            return await self.list(user_id, status=status, limit=limit)
        try:
            items = await self._store.asearch(
                memory_namespace(user_id),
                query=text,
                filter=filters or None,
                limit=max(1, limit),
            )
        except Exception:
            # 没有 embedding/index 的部署不支持语义检索；这是可降级能力，不是错误。
            return await self.list(user_id, status=status, limit=limit)

        records = [MemoryRecord.from_item(item) for item in items]
        return [record for record in records if self._matches(record, status=status)]

    @staticmethod
    def _matches(
        record: MemoryRecord,
        *,
        status: str | None = None,
        kind: str | None = None,
    ) -> bool:
        """对不支持 filter 的后端做本地兜底过滤。"""
        if status is not None and record.status != status:
            return False
        if kind is not None and record.kind != kind:
            return False
        return True


class InMemoryMemoryStore(LangGraphMemoryStore):
    """测试与本地开发用内存实现，行为与 LangGraph 内存 Store 一致。"""

    def __init__(self) -> None:
        super().__init__(InMemoryStore())


class StoreMemorySettingsStore:
    """把用户总开关存到 LangGraph Store 的 settings namespace。"""

    def __init__(self, store: BaseStore, *, default_enabled: bool = True):
        self._store = store
        self._default_enabled = bool(default_enabled)

    async def get(self, user_id: int | str) -> MemorySettings:
        item = await self._store.aget(settings_namespace(user_id), _SETTINGS_KEY)
        if item is None:
            return MemorySettings(enabled=self._default_enabled)
        value = dict(getattr(item, "value", None) or {})
        fallback = getattr(item, "updated_at", None) or _utcnow()
        return MemorySettings(
            enabled=bool(value.get("enabled", self._default_enabled)),
            updated_at=_parse_datetime(value.get("updated_at"), fallback),
        )

    async def set_enabled(self, user_id: int | str, enabled: bool) -> MemorySettings:
        now = _utcnow()
        await self._store.aput(
            settings_namespace(user_id),
            _SETTINGS_KEY,
            {"enabled": bool(enabled), "updated_at": _iso(now)},
        )
        return MemorySettings(enabled=bool(enabled), updated_at=now)


class SqlMemorySettingsStore:
    """把用户总开关存到业务表 ``agent_memory_settings``。"""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        default_enabled: bool = True,
    ):
        self._session_factory = session_factory
        self._default_enabled = bool(default_enabled)

    async def get(self, user_id: int | str) -> MemorySettings:
        async with self._session_factory() as session:
            row = await session.get(AgentMemorySettings, int(user_id))
            if row is None:
                return MemorySettings(enabled=self._default_enabled)
            return MemorySettings(enabled=row.enabled, updated_at=row.updated_at)

    async def set_enabled(self, user_id: int | str, enabled: bool) -> MemorySettings:
        async with self._session_factory() as session:
            row = await session.get(AgentMemorySettings, int(user_id))
            if row is None:
                row = AgentMemorySettings(user_id=int(user_id), enabled=bool(enabled))
                session.add(row)
            else:
                row.enabled = bool(enabled)
            await session.commit()
            await session.refresh(row)
            return MemorySettings(enabled=row.enabled, updated_at=row.updated_at)


class InMemoryMemorySettingsStore:
    """无 Store 后端的独立内存设置实现（测试/自定义 MemoryStore）。"""

    def __init__(self, *, default_enabled: bool = True):
        self._default_enabled = bool(default_enabled)
        self._values: dict[str, MemorySettings] = {}

    async def get(self, user_id: int | str) -> MemorySettings:
        return self._values.get(str(user_id), MemorySettings(enabled=self._default_enabled))

    async def set_enabled(self, user_id: int | str, enabled: bool) -> MemorySettings:
        settings = MemorySettings(enabled=bool(enabled), updated_at=_utcnow())
        self._values[str(user_id)] = settings
        return settings


def build_settings_store(
    store: MemoryStore,
    *,
    default_enabled: bool = True,
) -> MemorySettingsStore:
    """优先复用 Store 的 settings namespace；自定义存储则退化为内存设置。"""
    raw = getattr(store, "raw", None)
    if isinstance(raw, BaseStore):
        return StoreMemorySettingsStore(raw, default_enabled=default_enabled)
    return InMemoryMemorySettingsStore(default_enabled=default_enabled)


@asynccontextmanager
async def open_postgres_memory_store(
    conn_string: str,
    *,
    run_setup: bool = True,
    index: Any | None = None,
) -> AsyncIterator[LangGraphMemoryStore]:
    """打开生产用 ``AsyncPostgresStore`` 并包装为 :class:`LangGraphMemoryStore`。

    ``conn_string`` 使用 psycopg 3 连接串（例如
    ``postgresql://user:pass@host/db``），与业务 ORM 的 asyncpg 连接串不同。
    集成任务应在部署迁移阶段调用本函数（``run_setup=True`` 幂等建表）；
    ``index`` 传入 pgvector 配置后 ``search`` 才会走语义检索。
    """
    async with AsyncPostgresStore.from_conn_string(conn_string, index=index) as store:
        if run_setup:
            await store.setup()
        yield LangGraphMemoryStore(store)
