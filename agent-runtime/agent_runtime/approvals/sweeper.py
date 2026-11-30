"""审批超时清理任务。

多 worker 下用 ``ApprovalStore.claim_expired`` 的条件 UPDATE 抢占，只有赢家恢复图。
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .store import ApprovalStore

logger = logging.getLogger(__name__)

ExpiredHandler = Callable[[dict[str, Any]], Awaitable[None]]


class ApprovalSweeper:
    """周期性把超时 pending 审批置为 expired 并调用恢复回调。"""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        on_expired: ExpiredHandler,
        *,
        timeout_seconds: int = 600,
        interval_seconds: float = 15.0,
    ):
        self._session_factory = session_factory
        self._on_expired = on_expired
        self._timeout_seconds = max(1, timeout_seconds)
        self._interval_seconds = max(1.0, interval_seconds)
        self._task: asyncio.Task | None = None

    async def sweep_once(self, now: dt.datetime | None = None) -> int:
        cutoff = (now or dt.datetime.now(dt.UTC)) - dt.timedelta(seconds=self._timeout_seconds)
        async with self._session_factory() as session:
            rows = await ApprovalStore(session).claim_expired(cutoff)
        for row in rows:
            try:
                await self._on_expired(row)
            except Exception:  # noqa: BLE001 - 单个恢复失败不阻塞后续
                logger.exception("恢复超时审批失败 approval_id=%s", row.get("id"))
        return len(rows)

    async def _run(self) -> None:
        while True:
            try:
                await self.sweep_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 清理失败不终止任务
                logger.exception("审批超时清理失败")
            await asyncio.sleep(self._interval_seconds)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
