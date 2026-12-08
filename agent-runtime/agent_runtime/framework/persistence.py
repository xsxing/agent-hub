"""持久化：运行记录、事件流、FileStore 与取消标记。

本模块只依赖 SQLAlchemy ``AsyncSession`` 与 framework 的 pydantic 模型；
所有写操作自行 ``await commit()``，读操作不改变数据。

- :class:`RunStore`：运行生命周期与单会话互斥（DB 部分唯一索引保证跨 worker）；
- :class:`EventStore`：事件追加与按 ``after_id`` + ``limit`` 分页读取；
- :class:`FileStore` 协议 + :class:`DbFileStore` / :class:`LocalFileStore`：
  按会话隔离的文件存取，默认使用数据库实现以适配多 worker。

安全约定：事件与文件内容不写入令牌、API Key 或认证请求头，由调用方保证；
本层只落传进来的安全字段。
"""

from __future__ import annotations

import asyncio
import builtins
import datetime as dt
import uuid
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pydantic import TypeAdapter
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AgentEvent, AgentFile, AgentRun
from .models import Event, Usage

#: 运行状态；running 之外的都视为终态
RUN_STATUSES = ("running", "completed", "loop_cap", "cancelled", "error", "handoff")
TERMINAL_STATUSES = ("completed", "loop_cap", "cancelled", "error", "handoff")

#: Event 是判别联合，读取时用它反序列化 JSONB payload
_EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)


class SessionBusy(Exception):
    """同一会话已有 running 运行，无法再创建新运行（接口层映射 409）。"""


# 超过该时长的 running 视为进程崩溃遗留；start 时自动置为 error，
# 避免会话因为一条永远结束不了的记录永久 409。
STALE_RUN_AFTER = dt.timedelta(minutes=15)


def _utc_now() -> dt.datetime:
    """当前 UTC 时间（带时区），用于结束时间/updated_at。"""
    return dt.datetime.now(dt.UTC)


def _metrics_json(metrics: dict | Usage | None) -> dict | None:
    """把 metrics 归一为可写入 JSONB 的普通 dict。"""
    if metrics is None:
        return None
    if isinstance(metrics, Usage):
        return metrics.model_dump(mode="json")
    return dict(metrics)


class RunStore:
    """运行记录的生命周期存储。

    ``start`` 依赖 ``uq_agent_runs_running_session`` 部分唯一索引：同一会话
    并发开始运行时数据库只允许一个成功，其余抛 :class:`SessionBusy`。
    """

    def __init__(self, session: AsyncSession):
        self._session = session

    async def start(self, session_id: str, agent: str) -> str:
        """创建一条 running 运行并返回 uuid4 run_id；冲突抛 SessionBusy。

        先回收超过 STALE_RUN_AFTER 的 running 记录（进程崩溃遗留），
        再插入新的 running；正常运行互斥仍由部分唯一索引保证。
        """
        now = _utc_now()
        await self._session.execute(
            update(AgentRun)
            .where(
                AgentRun.session_id == session_id,
                AgentRun.status == "running",
                AgentRun.started_at < now - STALE_RUN_AFTER,
            )
            .values(status="error", finished_at=now)
        )
        await self._session.flush()

        run_id = str(uuid.uuid4())
        self._session.add(
            AgentRun(
                id=run_id,
                session_id=session_id,
                agent=agent,
                status="running",
            )
        )
        try:
            await self._session.commit()
        except IntegrityError as exc:
            # 唯一索引冲突；回滚后调用方可继续处理其他请求
            await self._session.rollback()
            raise SessionBusy(f"会话 {session_id!r} 已有运行中的 agent") from exc
        return run_id

    async def is_busy(self, session_id: str) -> bool:
        """只读预检：该会话当前是否有运行中的 run（不创建记录）。"""
        result = await self._session.execute(
            select(AgentRun.id)
            .where(AgentRun.session_id == session_id, AgentRun.status == "running")
            .limit(1)
        )
        return result.first() is not None

    async def finish(
        self,
        run_id: str,
        status: str,
        metrics: dict | Usage | None = None,
    ) -> None:
        """把运行置为终态并写入结束时间；metrics 为 Usage 或普通 dict。"""
        if status not in TERMINAL_STATUSES:
            raise ValueError(f"status 必须是终态 {TERMINAL_STATUSES} 之一，收到 {status!r}")
        values: dict = {
            "status": status,
            "finished_at": _utc_now(),
        }
        if metrics is not None:
            values["metrics"] = _metrics_json(metrics)
        await self._session.execute(update(AgentRun).where(AgentRun.id == run_id).values(**values))
        await self._session.commit()

    async def request_cancel(self, session_id: str) -> bool:
        """把会话当前 running 运行标记为请求取消。

        返回是否确实更新了运行中的记录；对已结束/不存在返回 False（幂等）。
        """
        result = await self._session.execute(
            update(AgentRun)
            .where(
                AgentRun.session_id == session_id,
                AgentRun.status == "running",
                AgentRun.cancel_requested.is_(False),
            )
            .values(cancel_requested=True)
        )
        await self._session.commit()
        return result.rowcount > 0  # type: ignore[attr-defined]

    async def is_cancelled(self, run_id: str) -> bool:
        """读取取消标记；运行不存在时返回 False。"""
        flag = await self._session.scalar(
            select(AgentRun.cancel_requested).where(AgentRun.id == run_id)
        )
        return bool(flag)

    async def get(self, session_id: str) -> dict | None:
        """返回会话最近一条运行记录的 dict；没有运行返回 None。

        排序键为 started_at，id 只作为同一时刻的稳定兜底。
        """
        row = (
            await self._session.scalars(
                select(AgentRun)
                .where(AgentRun.session_id == session_id)
                .order_by(AgentRun.started_at.desc(), AgentRun.id.desc())
                .limit(1)
            )
        ).first()
        if row is None:
            return None
        return {
            "id": row.id,
            "session_id": row.session_id,
            "agent": row.agent,
            "status": row.status,
            "cancel_requested": row.cancel_requested,
            "started_at": row.started_at,
            "finished_at": row.finished_at,
            "metrics": row.metrics,
        }

    async def usage(self, session_id: str) -> dict:
        """聚合会话所有运行的 token/成本/耗时（缺失字段按 0 处理）。

        缓存 token 先累加再计算命中率，避免把各运行比例做平均；缺少
        ``cache_miss_tokens`` 时回退到 ``hit / prompt_tokens``，两者都不可
        计算时不返回 ``cache_hit_rate``。
        """
        rows = (
            await self._session.scalars(select(AgentRun).where(AgentRun.session_id == session_id))
        ).all()
        totals: dict[str, Any] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "cost": 0.0,
            "latency_ms": 0.0,
            "llm_calls": 0,
            "runs": len(rows),
            "cache_hit_tokens": 0,
            "cache_miss_tokens": 0,
            "cache_write_tokens": 0,
        }
        cache_seen = {
            "cache_hit_tokens": False,
            "cache_miss_tokens": False,
            "cache_write_tokens": False,
        }
        cost_basis: str | None = None
        reset_reasons: dict[str, int] = {}
        for row in rows:
            metrics = row.metrics or {}
            for key in ("prompt_tokens", "completion_tokens", "total_tokens", "llm_calls"):
                value = metrics.get(key)
                if isinstance(value, (int, float)):
                    totals[key] += value
            for key in ("cost", "latency_ms"):
                value = metrics.get(key)
                if isinstance(value, (int, float)):
                    totals[key] += value
            for key in cache_seen:
                value = metrics.get(key)
                if isinstance(value, int):
                    totals[key] += value
                    cache_seen[key] = True
            basis = metrics.get("cost_basis")
            if basis == "upper_bound":
                cost_basis = "upper_bound"
            elif basis == "cache_aware" and cost_basis != "upper_bound":
                cost_basis = "cache_aware"
            reasons = metrics.get("cache_reset_reasons")
            if isinstance(reasons, list):
                for reason in reasons:
                    if isinstance(reason, str) and reason:
                        reset_reasons[reason] = reset_reasons.get(reason, 0) + 1

        hit = totals["cache_hit_tokens"]
        miss = totals["cache_miss_tokens"]
        if cache_seen["cache_miss_tokens"] and hit + miss > 0:
            totals["cache_hit_rate"] = hit / (hit + miss)
        elif cache_seen["cache_hit_tokens"] and totals["prompt_tokens"] > 0:
            totals["cache_hit_rate"] = hit / totals["prompt_tokens"]
        totals["cost_basis"] = cost_basis
        totals["cache_reset_reasons"] = reset_reasons
        return totals

    async def previous_metrics(
        self,
        session_id: str,
        *,
        exclude_run_id: str | None = None,
    ) -> dict | None:
        """返回会话中最近一次终态运行的 metrics；没有则返回 None。

        排序键为 ``started_at`` desc，``id`` desc 作为同一时刻的稳定兜底；
        ``exclude_run_id`` 用于排除当前运行（例如运行开始时的对比）。
        """
        stmt = select(AgentRun.metrics).where(
            AgentRun.session_id == session_id,
            AgentRun.status.in_(TERMINAL_STATUSES),
        )
        if exclude_run_id is not None:
            stmt = stmt.where(AgentRun.id != exclude_run_id)
        stmt = stmt.order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1)
        return await self._session.scalar(stmt)


async def purge_older_than(session: AsyncSession, cutoff: dt.datetime) -> dict[str, int]:
    """删除早于 cutoff 的运行、事件与文件，返回各类删除数量。

    cutoff 必须带时区；只删除 started_at/updated_at 早于它的记录，
    未过期会话不受影响。
    """
    run_ids = list(await session.scalars(select(AgentRun.id).where(AgentRun.started_at < cutoff)))
    events = 0
    runs = 0
    if run_ids:
        events = (
            await session.execute(delete(AgentEvent).where(AgentEvent.run_id.in_(run_ids)))
        ).rowcount  # type: ignore[attr-defined]
        runs = (await session.execute(delete(AgentRun).where(AgentRun.id.in_(run_ids)))).rowcount  # type: ignore[attr-defined]
    files = (await session.execute(delete(AgentFile).where(AgentFile.updated_at < cutoff))).rowcount  # type: ignore[attr-defined]
    await session.commit()
    return {"runs": runs, "events": events, "files": files}


class EventStore:
    """事件流存储：追加事件、按会话分页读取并反序列化回 Event。"""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def append(self, event: Event) -> int:
        """持久化一条事件并返回数据库生成的全局递增 id。

        payload 保存 ``event.model_dump(mode="json")``；事件内容不能含
        令牌/API Key/请求头（调用方保证）。
        """
        payload = event.model_dump(mode="json")
        row = AgentEvent(
            session_id=event.session_id,
            run_id=event.run_id or None,
            agent=event.agent,
            kind=event.kind,
            payload=payload,
            created_at=event.created_at,
        )
        self._session.add(row)
        # flush 触发 Identity 生成，拿到 id 后再 commit
        await self._session.flush()
        event_id = row.id
        await self._session.commit()
        return event_id

    async def list(self, session_id: str, after_id: int = 0, limit: int = 100) -> list[Event]:
        """按 id 升序返回 ``id > after_id`` 的事件，最多 limit 条。

        分页语义：把上一页最后一条的 id 作为下一次的 ``after_id``，直到
        返回空列表即可拿全，不会丢事件。
        """
        if limit <= 0:
            return []
        rows = (
            await self._session.scalars(
                select(AgentEvent)
                .where(
                    AgentEvent.session_id == session_id,
                    AgentEvent.id > after_id,
                )
                .order_by(AgentEvent.id.asc())
                .limit(limit)
            )
        ).all()
        events: list[Event] = []
        for row in rows:
            event = _EVENT_ADAPTER.validate_python(row.payload)
            event.id = row.id  # 回填持久化 id（payload 里的 id 是写入时的 None）
            events.append(event)
        return events


@runtime_checkable
class FileStore(Protocol):
    """按会话隔离的文件存储协议（read/write/list/delete/exists）。"""

    async def read(self, session_id: str, path: str) -> bytes | None:
        """读取文件；不存在返回 None。"""
        ...

    async def write(
        self,
        session_id: str,
        path: str,
        content: bytes,
        content_type: str | None = None,
    ) -> None:
        """写入/覆盖文件。"""
        ...

    async def list(self, session_id: str, prefix: str = "") -> list[str]:
        """列出会话内以 prefix 开头的文件路径（POSIX 相对路径，升序）。"""
        ...

    async def delete(self, session_id: str, path: str) -> bool:
        """删除文件；确实删除了返回 True，不存在返回 False。"""
        ...

    async def exists(self, session_id: str, path: str) -> bool:
        """文件是否存在。"""
        ...


class DbFileStore:
    """数据库版 FileStore：agent_files 按 (session_id, path) 唯一，跨 worker 一致。

    写入使用 PostgreSQL ``INSERT ... ON CONFLICT DO UPDATE`` 做 upsert，
    多个 worker 同时写同一路径时不会因唯一约束报错。
    """

    def __init__(self, session: AsyncSession):
        self._session = session

    async def read(self, session_id: str, path: str) -> bytes | None:
        content = await self._session.scalar(
            select(AgentFile.content).where(
                AgentFile.session_id == session_id,
                AgentFile.path == path,
            )
        )
        return None if content is None else bytes(content)

    async def write(
        self,
        session_id: str,
        path: str,
        content: bytes,
        content_type: str | None = None,
    ) -> None:
        raw = bytes(content)
        now = _utc_now()
        stmt = (
            pg_insert(AgentFile)
            .values(
                id=str(uuid.uuid4()),
                session_id=session_id,
                path=path,
                content=raw,
                content_type=content_type,
                size=len(raw),
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=[AgentFile.session_id, AgentFile.path],
                set_={
                    "content": raw,
                    "content_type": content_type,
                    "size": len(raw),
                    "updated_at": now,
                },
            )
        )
        await self._session.execute(stmt)
        await self._session.commit()

    async def list(self, session_id: str, prefix: str = "") -> list[str]:
        rows = (
            await self._session.scalars(
                select(AgentFile.path)
                .where(
                    AgentFile.session_id == session_id,
                    AgentFile.path.startswith(prefix, autoescape=True),
                )
                .order_by(AgentFile.path.asc())
            )
        ).all()
        return list(rows)

    async def delete(self, session_id: str, path: str) -> bool:
        result = await self._session.execute(
            delete(AgentFile).where(
                AgentFile.session_id == session_id,
                AgentFile.path == path,
            )
        )
        await self._session.commit()
        return result.rowcount > 0  # type: ignore[attr-defined]

    async def exists(self, session_id: str, path: str) -> bool:
        found = await self._session.scalar(
            select(AgentFile.id).where(
                AgentFile.session_id == session_id,
                AgentFile.path == path,
            )
        )
        return found is not None


class LocalFileStore:
    """本地文件版 FileStore：文件落在 ``<root>/<session_id>/<path>``。

    仅用于开发/单机。所有路径先 ``resolve()`` 再校验必须位于会话根目录内，
    拒绝绝对路径、``..`` 与符号链接逃逸；缺失读取返回 None。
    同步文件 IO 通过 ``asyncio.to_thread`` 执行，不阻塞事件循环。
    """

    def __init__(self, root: Path):
        self._root = Path(root).expanduser().resolve()

    def _session_root(self, session_id: str) -> Path:
        """解析并校验会话根目录，避免 session_id 本身带路径分隔符逃逸。"""
        if not session_id:
            raise ValueError("session_id 不能为空")
        raw = Path(session_id)
        if raw.is_absolute() or len(raw.parts) != 1 or session_id in {".", ".."}:
            raise ValueError(f"非法 session_id: {session_id!r}")
        root = (self._root / session_id).resolve()
        if root != self._root and self._root not in root.parents:
            raise ValueError(f"会话目录逃逸: {session_id!r}")
        return root

    def _resolve(self, session_id: str, path: str) -> Path:
        """把 (session_id, path) 解析为绝对路径并做越界检查。"""
        if not path:
            raise ValueError("path 不能为空")
        session_root = self._session_root(session_id)
        # Path 会把绝对路径直接替换掉 session_root，resolve 后再统一校验
        target = (session_root / path).resolve()
        if target == session_root:
            raise ValueError("path 必须指向文件而不是会话根目录")
        if session_root not in target.parents:
            raise ValueError(f"路径逃逸会话根目录: {path!r}")
        return target

    async def read(self, session_id: str, path: str) -> bytes | None:
        return await asyncio.to_thread(self._read_sync, session_id, path)

    def _read_sync(self, session_id: str, path: str) -> bytes | None:
        target = self._resolve(session_id, path)
        if not target.is_file():
            return None
        return target.read_bytes()

    async def write(
        self,
        session_id: str,
        path: str,
        content: bytes,
        content_type: str | None = None,  # 本地实现不保存 MIME，仅保持协议一致
    ) -> None:
        await asyncio.to_thread(self._write_sync, session_id, path, content)

    def _write_sync(self, session_id: str, path: str, content: bytes) -> None:
        target = self._resolve(session_id, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(bytes(content))

    async def list(self, session_id: str, prefix: str = "") -> builtins.list[str]:
        return await asyncio.to_thread(self._list_sync, session_id, prefix)

    def _list_sync(self, session_id: str, prefix: str) -> builtins.list[str]:
        root = self._session_root(session_id)
        if not root.is_dir():
            return []
        paths: list[str] = []
        for item in root.rglob("*"):
            # 跳过符号链接，避免把指向根外的条目暴露出来
            if item.is_symlink() or not item.is_file():
                continue
            relative = item.relative_to(root).as_posix()
            if relative.startswith(prefix):
                paths.append(relative)
        return sorted(paths)

    async def delete(self, session_id: str, path: str) -> bool:
        return await asyncio.to_thread(self._delete_sync, session_id, path)

    def _delete_sync(self, session_id: str, path: str) -> bool:
        target = self._resolve(session_id, path)
        if not target.is_file():
            return False
        target.unlink()
        return True

    async def exists(self, session_id: str, path: str) -> bool:
        return await asyncio.to_thread(self._exists_sync, session_id, path)

    def _exists_sync(self, session_id: str, path: str) -> bool:
        return self._resolve(session_id, path).is_file()
