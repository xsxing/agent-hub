"""运行时提示词解析：发布版本 / A/B 实验 / preset 回退与确定性分流。

每次运行在应用层解析一次「生效 system prompt」：

1. 若该 agent 存在 ``active`` 实验：按
   ``sha256("<experiment_id>:<session_id 或 user:<user_id>>") mod 100`` 与
   ``traffic_b_percent`` 确定性分到变体 A/B；
2. 否则若存在 ``published`` 版本：使用该版本的 system prompt；
3. 否则回退到 preset ``AgentSpec.system_prompt``。

解析结果在应用进程内按 agent 缓存（默认 ``DEFAULT_CACHE_TTL_SECONDS`` 秒），
发布/回滚/实验启停时由管理 API 立即失效对应 agent 的缓存；多 worker 部署下
其他进程最迟在 TTL 后看到变更。数据库读取失败时记录警告并回退 preset
（fail-open，不阻塞对话），诊断中标记 ``prompt_fallback_reason="db_error"``。
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..framework.models import AgentSpec
from ..models import PromptExperiment, PromptVersion

DEFAULT_CACHE_TTL_SECONDS = 5.0
PromptSource = Literal["preset", "published", "experiment"]
Variant = Literal["a", "b"]

# 进程内缓存代际：管理服务（含直接调用 service 的测试/脚本）每次修改后自增，
# 使所有 PromptResolver 实例的旧缓存条目立即失效，无需逐个持有引用。
_CACHE_GENERATION = 0


def bump_prompt_cache_generation() -> None:
    """标记进程内所有提示词解析器缓存失效。"""
    global _CACHE_GENERATION
    _CACHE_GENERATION += 1


@dataclass(frozen=True)
class PromptVersionSnapshot:
    """运行时需要的版本最小快照（不含审计字段）。"""

    id: int
    version: int
    system_prompt: str


@dataclass(frozen=True)
class PromptSnapshot:
    """某 agent 当前的发布版本与活动实验快照。"""

    published: PromptVersionSnapshot | None = None
    experiment_id: int | None = None
    experiment_name: str | None = None
    traffic_b_percent: int = 0
    variant_a: PromptVersionSnapshot | None = None
    variant_b: PromptVersionSnapshot | None = None


@dataclass(frozen=True)
class ResolvedPrompt:
    """一次运行实际生效的 system prompt 及来源信息。"""

    system_prompt: str
    source: PromptSource
    version_id: int | None = None
    version: int | None = None
    variant: Variant | None = None
    experiment_id: int | None = None
    experiment_name: str | None = None
    fallback_reason: str | None = None

    def diagnostics(self) -> dict[str, Any]:
        """转换为写入运行 diagnostics/metrics 的扁平字段。"""
        data: dict[str, Any] = {"prompt_source": self.source}
        if self.version_id is not None:
            data["prompt_version_id"] = self.version_id
        if self.version is not None:
            data["prompt_version"] = self.version
        if self.variant is not None:
            data["prompt_variant"] = self.variant
        if self.experiment_id is not None:
            data["prompt_experiment_id"] = self.experiment_id
        if self.experiment_name is not None:
            data["prompt_experiment_name"] = self.experiment_name
        if self.fallback_reason is not None:
            data["prompt_fallback_reason"] = self.fallback_reason
        return data


def assign_variant(
    experiment_id: int,
    traffic_b_percent: int,
    *,
    session_id: str | None = None,
    user_id: int | None = None,
) -> Variant:
    """按实验 id + 会话/用户标识确定性分配到变体 a 或 b。

    同一会话（或同一用户）在同一实验内始终得到同一变体；跨进程一致
    （使用 SHA-256，不依赖 Python 随机哈希）。``traffic_b_percent`` 为
    进入变体 B 的百分比：0 恒为 A，100 恒为 B。
    """
    if traffic_b_percent <= 0:
        return "a"
    if traffic_b_percent >= 100:
        return "b"
    key = session_id.strip() if isinstance(session_id, str) else ""
    if not key:
        key = f"user:{user_id}" if user_id is not None else "anonymous"
    digest = hashlib.sha256(f"{experiment_id}:{key}".encode()).digest()
    bucket = int.from_bytes(digest[:8], "big") % 100
    return "b" if bucket < traffic_b_percent else "a"


def _version_snapshot(row: PromptVersion) -> PromptVersionSnapshot:
    return PromptVersionSnapshot(
        id=int(row.id),
        version=int(row.version),
        system_prompt=row.system_prompt,
    )


class PromptResolver:
    """带进程内 TTL 缓存的提示词解析器；每次 app 实例持有独立缓存。"""

    def __init__(self, ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS):
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self._cache: dict[str, tuple[float, int, PromptSnapshot]] = {}

    def invalidate(self, agent_name: str | None = None) -> None:
        """清空指定 agent 或全部缓存；发布/回滚/实验启停后调用。"""
        if agent_name is None:
            self._cache.clear()
        else:
            self._cache.pop(agent_name, None)

    def _cached(self, agent_name: str) -> PromptSnapshot | None:
        entry = self._cache.get(agent_name)
        if entry is None:
            return None
        expires_at, generation, snapshot = entry
        if generation != _CACHE_GENERATION or time.monotonic() >= expires_at:
            self._cache.pop(agent_name, None)
            return None
        return snapshot

    def _store(self, agent_name: str, snapshot: PromptSnapshot) -> None:
        if self.ttl_seconds <= 0:
            return
        self._cache[agent_name] = (
            time.monotonic() + self.ttl_seconds,
            _CACHE_GENERATION,
            snapshot,
        )

    async def _load_snapshot(self, session: AsyncSession, agent_name: str) -> PromptSnapshot:
        active = await session.scalar(
            select(PromptExperiment)
            .where(
                PromptExperiment.agent_name == agent_name,
                PromptExperiment.status == "active",
            )
            .order_by(PromptExperiment.id.desc())
            .limit(1)
        )
        published = await session.scalar(
            select(PromptVersion)
            .where(
                PromptVersion.agent_name == agent_name,
                PromptVersion.status == "published",
            )
            .order_by(PromptVersion.version.desc())
            .limit(1)
        )
        variant_a: PromptVersionSnapshot | None = None
        variant_b: PromptVersionSnapshot | None = None
        if active is not None:
            ids = [active.variant_a_version_id, active.variant_b_version_id]
            rows = list(
                (
                    await session.scalars(select(PromptVersion).where(PromptVersion.id.in_(ids)))
                ).all()
            )
            by_id = {int(row.id): row for row in rows}
            chosen_a = by_id.get(int(active.variant_a_version_id))
            chosen_b = by_id.get(int(active.variant_b_version_id))
            variant_a = _version_snapshot(chosen_a) if chosen_a is not None else None
            variant_b = _version_snapshot(chosen_b) if chosen_b is not None else None
        return PromptSnapshot(
            published=_version_snapshot(published) if published is not None else None,
            experiment_id=int(active.id) if active is not None else None,
            experiment_name=active.name if active is not None else None,
            traffic_b_percent=int(active.traffic_b_percent) if active is not None else 0,
            variant_a=variant_a,
            variant_b=variant_b,
        )

    async def _snapshot_for(self, session: AsyncSession, agent_name: str) -> PromptSnapshot:
        snapshot = self._cached(agent_name)
        if snapshot is not None:
            return snapshot
        try:
            # 只读查询放在 SAVEPOINT 内：提示词表缺失/查询失败时回滚该保存点，
            # 不让整个请求事务进入 aborted 状态，后续业务查询仍可继续。
            if isinstance(session, AsyncSession):
                async with session.begin_nested():
                    snapshot = await self._load_snapshot(session, agent_name)
            else:
                snapshot = await self._load_snapshot(session, agent_name)
        except Exception as exc:  # noqa: BLE001 - 提示词解析失败降级为 preset
            # Alembic env 的 fileConfig 会禁用导入时已存在的非配置 logger
            # （测试里每个用例迁移一次）。降级告警必须可见，因此按需获取并在
            # 被禁用时重新启用本模块 logger。
            log = logging.getLogger(__name__)
            if getattr(log, "disabled", False):
                log.disabled = False
            log.warning(
                "加载提示词版本失败，回退到 preset agent=%s error=%s",
                agent_name,
                type(exc).__name__,
            )
            raise _PromptLoadError from exc
        self._store(agent_name, snapshot)
        return snapshot

    async def resolve(
        self,
        session: AsyncSession,
        agent_name: str,
        preset_prompt: str,
        *,
        session_id: str | None = None,
        user_id: int | None = None,
        force_refresh: bool = False,
    ) -> ResolvedPrompt:
        """解析某 agent 本次运行的生效 system prompt（含降级语义）。"""
        if force_refresh:
            self.invalidate(agent_name)
        try:
            snapshot = await self._snapshot_for(session, agent_name)
        except _PromptLoadError:
            return ResolvedPrompt(
                system_prompt=preset_prompt,
                source="preset",
                fallback_reason="db_error",
            )
        return resolve_from_snapshot(
            snapshot,
            preset_prompt,
            session_id=session_id,
            user_id=user_id,
        )


class _PromptLoadError(Exception):
    """内部标记：快照加载失败，已记录日志。"""


def resolve_from_snapshot(
    snapshot: PromptSnapshot,
    preset_prompt: str,
    *,
    session_id: str | None = None,
    user_id: int | None = None,
) -> ResolvedPrompt:
    """根据快照决定生效提示词；纯函数，便于单元测试。"""
    if snapshot.experiment_id is not None:
        variant = assign_variant(
            snapshot.experiment_id,
            snapshot.traffic_b_percent,
            session_id=session_id,
            user_id=user_id,
        )
        chosen = snapshot.variant_b if variant == "b" else snapshot.variant_a
        if chosen is not None:
            return ResolvedPrompt(
                system_prompt=chosen.system_prompt,
                source="experiment",
                version_id=chosen.id,
                version=chosen.version,
                variant=variant,
                experiment_id=snapshot.experiment_id,
                experiment_name=snapshot.experiment_name,
            )
    if snapshot.published is not None:
        return ResolvedPrompt(
            system_prompt=snapshot.published.system_prompt,
            source="published",
            version_id=snapshot.published.id,
            version=snapshot.published.version,
        )
    return ResolvedPrompt(system_prompt=preset_prompt, source="preset")


async def resolve_agent_prompt(
    session: AsyncSession,
    agent: AgentSpec,
    *,
    session_id: str | None = None,
    user_id: int | None = None,
    resolver: PromptResolver | None = None,
    force_refresh: bool = False,
) -> tuple[AgentSpec, dict[str, Any]]:
    """解析并替换 AgentSpec.system_prompt，返回 (新 spec, 运行诊断字段)。

    只替换 ``system_prompt``；工具、审批策略、history_limit 等仍来自 preset，
    且调用方应在 workspace/knowledge/skills/web_search/prompt_security 之前调用，
    保持既有提示词组装顺序。
    """
    active_resolver = resolver or PromptResolver()
    resolved = await active_resolver.resolve(
        session,
        agent.name,
        agent.system_prompt,
        session_id=session_id,
        user_id=user_id,
        force_refresh=force_refresh,
    )
    updated = agent
    if resolved.system_prompt != agent.system_prompt:
        updated = agent.model_copy(update={"system_prompt": resolved.system_prompt})
    return updated, resolved.diagnostics()
