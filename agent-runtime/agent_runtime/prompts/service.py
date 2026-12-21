"""提示词版本与 A/B 实验的管理服务（校验、状态机与序列化）。

状态机：

- ``prompt_versions``：新建为 ``draft``；``draft`` 可编辑/删除；发布后为
  ``published``（此前发布版本转 ``archived``）；``archived`` 可通过
  publish/rollback 重新发布。已发布/已归档版本内容不可再修改或删除。
- ``prompt_experiments``：新建为 ``draft``；``draft``/``stopped`` 可编辑；
  启动后为 ``active``（同一 agent 只能一个 active）；停止后为 ``stopped``。
  手动发布/回滚任意版本会自动停止该 agent 的 active 实验，确保发布立即生效；
  没有 active 实验时运行时使用当前 ``published`` 版本。

本层只负责业务与提交；路由层负责鉴权、审计日志与 HTTP 错误映射。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..framework.models import AgentSpec
from ..models import PromptExperiment, PromptVersion
from .registry import DEFAULT_CACHE_TTL_SECONDS, bump_prompt_cache_generation

VERSION_STATUSES = ("draft", "published", "archived")
EXPERIMENT_STATUSES = ("draft", "active", "stopped")
MAX_LABEL_LENGTH = 120
MAX_NOTES_LENGTH = 2000
MAX_EXPERIMENT_NAME_LENGTH = 120


class PromptError(Exception):
    """业务校验/状态机错误；``status_code`` 供路由层映射 HTTP 状态。"""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def require_agent(agent_name: str) -> AgentSpec:
    """校验 agent 存在且启用；不存在抛 404。"""
    from ..agents import get_agent

    spec = get_agent(agent_name)
    if spec is None:
        raise PromptError(404, "not_found", f"agent {agent_name} 不存在")
    return spec


def _normalize_optional_text(value: str | None, field: str, max_length: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PromptError(400, "invalid_request", f"{field} 必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise PromptError(400, "invalid_request", f"{field} 不能超过 {max_length} 个字符")
    return cleaned


def _validate_prompt_text(value: str | None) -> str:
    if not isinstance(value, str):
        raise PromptError(400, "invalid_request", "system_prompt 必须是字符串")
    if not value.strip():
        raise PromptError(400, "invalid_request", "system_prompt 不能为空")
    return value


def prompt_version_public(row: PromptVersion) -> dict[str, Any]:
    return {
        "id": row.id,
        "agent_name": row.agent_name,
        "version": row.version,
        "system_prompt": row.system_prompt,
        "status": row.status,
        "notes": row.notes,
        "label": row.label,
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
        "published_at": _iso(row.published_at),
        "archived_at": _iso(row.archived_at),
    }


def prompt_version_metadata(row: PromptVersion) -> dict[str, Any]:
    """登录用户只读视图：不含 system_prompt 正文。"""
    data = prompt_version_public(row)
    data.pop("system_prompt", None)
    return data


def prompt_experiment_public(
    row: PromptExperiment,
    versions_by_id: dict[int, PromptVersion] | None = None,
) -> dict[str, Any]:
    versions_by_id = versions_by_id or {}
    variant_a = versions_by_id.get(int(row.variant_a_version_id))
    variant_b = versions_by_id.get(int(row.variant_b_version_id))
    return {
        "id": row.id,
        "agent_name": row.agent_name,
        "name": row.name,
        "variant_a_version_id": row.variant_a_version_id,
        "variant_b_version_id": row.variant_b_version_id,
        "variant_a_version": variant_a.version if variant_a is not None else None,
        "variant_b_version": variant_b.version if variant_b is not None else None,
        "traffic_b_percent": row.traffic_b_percent,
        "status": row.status,
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


# ---------------------------------------------------------------------------
# 版本 CRUD / 发布 / 回滚
# ---------------------------------------------------------------------------


async def create_prompt_version(
    session: AsyncSession,
    agent_name: str,
    *,
    system_prompt: str | None = None,
    from_preset: bool = False,
    notes: str | None = None,
    label: str | None = None,
    created_by: int | None = None,
) -> PromptVersion:
    """创建草稿版本，版本号按 agent 从 1 自增。"""
    spec = require_agent(agent_name)
    if from_preset:
        if system_prompt is not None and str(system_prompt).strip():
            raise PromptError(
                400,
                "invalid_request",
                "from_preset=true 时不能同时提供 system_prompt",
            )
        text = spec.system_prompt
    elif system_prompt is None:
        text = spec.system_prompt
    else:
        text = _validate_prompt_text(system_prompt)
    cleaned_notes = _normalize_optional_text(notes, "notes", MAX_NOTES_LENGTH)
    cleaned_label = _normalize_optional_text(label, "label", MAX_LABEL_LENGTH)

    for attempt in range(5):
        max_version = int(
            await session.scalar(
                select(func.coalesce(func.max(PromptVersion.version), 0)).where(
                    PromptVersion.agent_name == agent_name
                )
            )
            or 0
        )
        row = PromptVersion(
            agent_name=agent_name,
            version=max_version + 1,
            system_prompt=text,
            status="draft",
            notes=cleaned_notes,
            label=cleaned_label,
            created_by=created_by,
            created_at=_utc_now(),
        )
        session.add(row)
        try:
            await session.commit()
            await session.refresh(row)
            return row
        except IntegrityError:
            await session.rollback()
            if attempt == 4:
                raise PromptError(409, "version_conflict", "创建提示词版本冲突，请重试") from None
    raise PromptError(409, "version_conflict", "创建提示词版本冲突，请重试")  # pragma: no cover


async def list_prompt_versions(session: AsyncSession, agent_name: str) -> list[PromptVersion]:
    require_agent(agent_name)
    stmt = (
        select(PromptVersion)
        .where(PromptVersion.agent_name == agent_name)
        .order_by(PromptVersion.version.asc())
    )
    return list((await session.scalars(stmt)).all())


async def get_prompt_version(session: AsyncSession, agent_name: str, version: int) -> PromptVersion:
    row = await session.scalar(
        select(PromptVersion).where(
            PromptVersion.agent_name == agent_name,
            PromptVersion.version == version,
        )
    )
    if row is None:
        raise PromptError(404, "not_found", f"提示词版本 {version} 不存在")
    return row


async def update_prompt_version(
    session: AsyncSession,
    agent_name: str,
    version: int,
    changes: dict[str, Any],
) -> PromptVersion:
    """仅草稿版本可编辑 system_prompt / notes / label。"""
    require_agent(agent_name)
    row = await get_prompt_version(session, agent_name, version)
    if row.status != "draft":
        raise PromptError(409, "version_not_draft", "只有草稿版本可以编辑")
    if "system_prompt" in changes:
        row.system_prompt = _validate_prompt_text(changes["system_prompt"])
    if "notes" in changes:
        row.notes = _normalize_optional_text(changes["notes"], "notes", MAX_NOTES_LENGTH)
    if "label" in changes:
        row.label = _normalize_optional_text(changes["label"], "label", MAX_LABEL_LENGTH)
    await session.commit()
    await session.refresh(row)
    return row


async def delete_prompt_version(session: AsyncSession, agent_name: str, version: int) -> int:
    """删除草稿版本；已发布/已归档版本不可删除。返回被删除行的 id。"""
    require_agent(agent_name)
    row = await get_prompt_version(session, agent_name, version)
    if row.status != "draft":
        raise PromptError(409, "version_not_draft", "只有草稿版本可以删除")
    row_id = int(row.id)
    await session.delete(row)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise PromptError(409, "version_in_use", "该版本仍被实验引用，无法删除") from None
    return row_id


@dataclass(frozen=True)
class PublishResult:
    version: PromptVersion
    previous_published_version: int | None
    stopped_experiment_id: int | None


async def publish_prompt_version(
    session: AsyncSession, agent_name: str, version: int
) -> PublishResult:
    """发布目标版本：归档当前发布版本并停止该 agent 的 active 实验。"""
    require_agent(agent_name)
    now = _utc_now()
    rows = list(
        (
            await session.scalars(
                select(PromptVersion)
                .where(PromptVersion.agent_name == agent_name)
                .with_for_update()
            )
        ).all()
    )
    target = next((row for row in rows if int(row.version) == version), None)
    if target is None:
        raise PromptError(404, "not_found", f"提示词版本 {version} 不存在")
    current = next(
        (row for row in rows if row.status == "published" and int(row.id) != int(target.id)),
        None,
    )
    previous_published = (
        int(current.version)
        if current is not None
        else (int(target.version) if target.status == "published" else None)
    )
    if target.status != "published":
        if current is not None:
            current.status = "archived"
            current.archived_at = now
            await session.flush()
        target.status = "published"
        target.published_at = now
        target.archived_at = None
        await session.flush()

    experiments = list(
        (
            await session.scalars(
                select(PromptExperiment)
                .where(
                    PromptExperiment.agent_name == agent_name,
                    PromptExperiment.status == "active",
                )
                .with_for_update()
            )
        ).all()
    )
    for experiment in experiments:
        experiment.status = "stopped"
        experiment.updated_at = now
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise PromptError(409, "publish_conflict", "发布提示词版本冲突，请重试") from None
    bump_prompt_cache_generation()
    await session.refresh(target)
    stopped_id = int(experiments[0].id) if experiments else None
    return PublishResult(
        version=target,
        previous_published_version=previous_published,
        stopped_experiment_id=stopped_id,
    )


async def rollback_prompt_version(
    session: AsyncSession, agent_name: str, version: int
) -> PublishResult:
    """回滚 = 重新发布目标历史版本（同 publish 语义，自动归档当前版本）。"""
    return await publish_prompt_version(session, agent_name, version)


# ---------------------------------------------------------------------------
# 实验 CRUD / 启停
# ---------------------------------------------------------------------------


def _validate_traffic(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PromptError(400, "invalid_request", "traffic_b_percent 必须是 0..100 的整数")
    if value < 0 or value > 100:
        raise PromptError(400, "invalid_request", "traffic_b_percent 必须在 0..100 之间")
    return value


def _normalize_experiment_name(value: Any) -> str:
    if not isinstance(value, str):
        raise PromptError(400, "invalid_request", "实验名称必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        raise PromptError(400, "invalid_request", "实验名称不能为空")
    if len(cleaned) > MAX_EXPERIMENT_NAME_LENGTH:
        raise PromptError(
            400,
            "invalid_request",
            f"实验名称不能超过 {MAX_EXPERIMENT_NAME_LENGTH} 个字符",
        )
    return cleaned


async def _resolve_variant_version(
    session: AsyncSession,
    agent_name: str,
    *,
    version_id: int | None,
    version_number: int | None,
    label: str,
) -> PromptVersion:
    if version_id is not None:
        row = await session.get(PromptVersion, version_id)
    elif version_number is not None:
        row = await session.scalar(
            select(PromptVersion).where(
                PromptVersion.agent_name == agent_name,
                PromptVersion.version == version_number,
            )
        )
    else:
        raise PromptError(
            400,
            "invalid_request",
            f"必须提供 {label} 的版本 id（{label}_version_id）",
        )
    if row is None:
        raise PromptError(400, "invalid_request", f"实验引用的 {label} 版本不存在")
    if row.agent_name != agent_name:
        raise PromptError(400, "invalid_request", f"实验引用的 {label} 版本不属于该 agent")
    if row.status == "draft":
        raise PromptError(
            400,
            "invalid_request",
            f"实验引用的 {label} 版本必须是已发布过的版本，不能使用草稿",
        )
    return row


async def _validate_experiment_variants(
    session: AsyncSession,
    agent_name: str,
    *,
    variant_a_version_id: int | None,
    variant_b_version_id: int | None,
    variant_a_version: int | None = None,
    variant_b_version: int | None = None,
) -> tuple[PromptVersion, PromptVersion]:
    variant_a = await _resolve_variant_version(
        session,
        agent_name,
        version_id=variant_a_version_id,
        version_number=variant_a_version,
        label="variant_a",
    )
    variant_b = await _resolve_variant_version(
        session,
        agent_name,
        version_id=variant_b_version_id,
        version_number=variant_b_version,
        label="variant_b",
    )
    if int(variant_a.id) == int(variant_b.id):
        raise PromptError(400, "invalid_request", "变体 A 与变体 B 不能是同一个版本")
    return variant_a, variant_b


async def _versions_by_ids(session: AsyncSession, ids: set[int]) -> dict[int, PromptVersion]:
    if not ids:
        return {}
    rows = list(
        (await session.scalars(select(PromptVersion).where(PromptVersion.id.in_(ids)))).all()
    )
    return {int(row.id): row for row in rows}


async def get_prompt_experiment(
    session: AsyncSession, agent_name: str, experiment_id: int
) -> PromptExperiment:
    row = await session.scalar(
        select(PromptExperiment).where(
            PromptExperiment.id == experiment_id,
            PromptExperiment.agent_name == agent_name,
        )
    )
    if row is None:
        raise PromptError(404, "not_found", "提示词实验不存在")
    return row


async def experiment_with_versions(session: AsyncSession, row: PromptExperiment) -> dict[str, Any]:
    versions = await _versions_by_ids(
        session, {int(row.variant_a_version_id), int(row.variant_b_version_id)}
    )
    return prompt_experiment_public(row, versions)


async def list_prompt_experiments(
    session: AsyncSession, agent_name: str, *, status: str | None = None
) -> list[dict[str, Any]]:
    require_agent(agent_name)
    if status is not None and status not in EXPERIMENT_STATUSES:
        raise PromptError(400, "invalid_request", "status 只能是 draft/active/stopped")
    stmt = select(PromptExperiment).where(PromptExperiment.agent_name == agent_name)
    if status is not None:
        stmt = stmt.where(PromptExperiment.status == status)
    rows = list((await session.scalars(stmt.order_by(PromptExperiment.id.asc()))).all())
    ids: set[int] = set()
    for row in rows:
        ids.add(int(row.variant_a_version_id))
        ids.add(int(row.variant_b_version_id))
    versions = await _versions_by_ids(session, ids)
    return [prompt_experiment_public(row, versions) for row in rows]


async def create_prompt_experiment(
    session: AsyncSession,
    agent_name: str,
    *,
    name: str,
    variant_a_version_id: int | None = None,
    variant_b_version_id: int | None = None,
    variant_a_version: int | None = None,
    variant_b_version: int | None = None,
    traffic_b_percent: int = 50,
    created_by: int | None = None,
) -> PromptExperiment:
    require_agent(agent_name)
    cleaned_name = _normalize_experiment_name(name)
    traffic = _validate_traffic(traffic_b_percent)
    variant_a, variant_b = await _validate_experiment_variants(
        session,
        agent_name,
        variant_a_version_id=variant_a_version_id,
        variant_b_version_id=variant_b_version_id,
        variant_a_version=variant_a_version,
        variant_b_version=variant_b_version,
    )
    now = _utc_now()
    row = PromptExperiment(
        agent_name=agent_name,
        name=cleaned_name,
        variant_a_version_id=int(variant_a.id),
        variant_b_version_id=int(variant_b.id),
        traffic_b_percent=traffic,
        status="draft",
        created_by=created_by,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def update_prompt_experiment(
    session: AsyncSession,
    agent_name: str,
    experiment_id: int,
    changes: dict[str, Any],
) -> PromptExperiment:
    require_agent(agent_name)
    row = await get_prompt_experiment(session, agent_name, experiment_id)
    if row.status == "active":
        raise PromptError(409, "experiment_active", "进行中的实验不能修改，请先停止")
    if "name" in changes:
        row.name = _normalize_experiment_name(changes["name"])
    if "traffic_b_percent" in changes:
        row.traffic_b_percent = _validate_traffic(changes["traffic_b_percent"])
    variants_changed = any(
        key
        in (
            "variant_a_version_id",
            "variant_b_version_id",
            "variant_a_version",
            "variant_b_version",
        )
        for key in changes
    )
    if variants_changed:
        variant_a_version_id = changes.get("variant_a_version_id", row.variant_a_version_id)
        variant_b_version_id = changes.get("variant_b_version_id", row.variant_b_version_id)
        variant_a_version = changes.get("variant_a_version")
        variant_b_version = changes.get("variant_b_version")
        # 若只传了版本号，忽略旧的 id，按版本号重新解析。
        if "variant_a_version" in changes and "variant_a_version_id" not in changes:
            variant_a_version_id = None
        if "variant_b_version" in changes and "variant_b_version_id" not in changes:
            variant_b_version_id = None
        variant_a, variant_b = await _validate_experiment_variants(
            session,
            agent_name,
            variant_a_version_id=variant_a_version_id,
            variant_b_version_id=variant_b_version_id,
            variant_a_version=variant_a_version,
            variant_b_version=variant_b_version,
        )
        row.variant_a_version_id = int(variant_a.id)
        row.variant_b_version_id = int(variant_b.id)
    row.updated_at = _utc_now()
    await session.commit()
    await session.refresh(row)
    return row


async def delete_prompt_experiment(
    session: AsyncSession, agent_name: str, experiment_id: int
) -> int:
    require_agent(agent_name)
    row = await get_prompt_experiment(session, agent_name, experiment_id)
    if row.status == "active":
        raise PromptError(409, "experiment_active", "进行中的实验不能删除，请先停止")
    row_id = int(row.id)
    await session.delete(row)
    await session.commit()
    return row_id


async def start_prompt_experiment(
    session: AsyncSession, agent_name: str, experiment_id: int
) -> PromptExperiment:
    require_agent(agent_name)
    row = await get_prompt_experiment(session, agent_name, experiment_id)
    if row.status == "active":
        return row
    await _validate_experiment_variants(
        session,
        agent_name,
        variant_a_version_id=int(row.variant_a_version_id),
        variant_b_version_id=int(row.variant_b_version_id),
    )
    other = await session.scalar(
        select(PromptExperiment).where(
            PromptExperiment.agent_name == agent_name,
            PromptExperiment.status == "active",
            PromptExperiment.id != row.id,
        )
    )
    if other is not None:
        raise PromptError(
            409,
            "experiment_active_exists",
            "该 agent 已有进行中的实验，请先停止后再启动",
        )
    now = _utc_now()
    row.status = "active"
    row.updated_at = now
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise PromptError(
            409,
            "experiment_active_exists",
            "该 agent 已有进行中的实验，请先停止后再启动",
        ) from None
    bump_prompt_cache_generation()
    await session.refresh(row)
    return row


async def stop_prompt_experiment(
    session: AsyncSession, agent_name: str, experiment_id: int
) -> PromptExperiment:
    require_agent(agent_name)
    row = await get_prompt_experiment(session, agent_name, experiment_id)
    if row.status == "stopped":
        return row
    if row.status == "draft":
        raise PromptError(409, "experiment_not_active", "草稿实验尚未启动")
    row.status = "stopped"
    row.updated_at = _utc_now()
    await session.commit()
    bump_prompt_cache_generation()
    await session.refresh(row)
    return row


# ---------------------------------------------------------------------------
# 总览
# ---------------------------------------------------------------------------


async def prompt_overview(session: AsyncSession) -> list[dict[str, Any]]:
    """所有启用 agent 的当前发布版本、活动实验与版本数量。"""
    from ..agents import list_agents

    agents = list_agents()
    names = [spec.name for spec in agents]
    if not names:
        return []
    counts_rows = (
        await session.execute(
            select(PromptVersion.agent_name, func.count())
            .where(PromptVersion.agent_name.in_(names))
            .group_by(PromptVersion.agent_name)
        )
    ).all()
    counts = {str(name): int(count) for name, count in counts_rows}
    published_rows = list(
        (
            await session.scalars(
                select(PromptVersion).where(
                    PromptVersion.agent_name.in_(names),
                    PromptVersion.status == "published",
                )
            )
        ).all()
    )
    published_by_agent = {row.agent_name: row for row in published_rows}
    active_rows = list(
        (
            await session.scalars(
                select(PromptExperiment).where(
                    PromptExperiment.agent_name.in_(names),
                    PromptExperiment.status == "active",
                )
            )
        ).all()
    )
    active_by_agent = {row.agent_name: row for row in active_rows}
    variant_ids: set[int] = set()
    for row in active_rows:
        variant_ids.add(int(row.variant_a_version_id))
        variant_ids.add(int(row.variant_b_version_id))
    versions_by_id = await _versions_by_ids(session, variant_ids)
    items: list[dict[str, Any]] = []
    for spec in agents:
        published = published_by_agent.get(spec.name)
        active = active_by_agent.get(spec.name)
        items.append(
            {
                "agent_name": spec.name,
                "name": spec.name,
                "title": spec.title,
                "description": spec.description,
                "preset_system_prompt": spec.system_prompt,
                "versions_count": counts.get(spec.name, 0),
                "published_version": (
                    prompt_version_public(published) if published is not None else None
                ),
                "active_experiment": (
                    prompt_experiment_public(active, versions_by_id) if active is not None else None
                ),
            }
        )
    return items


def strip_overview_prompts(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """登录用户只读总览：去掉 preset/版本正文，仅保留元数据。"""
    result: list[dict[str, Any]] = []
    for item in items:
        public = {key: value for key, value in item.items() if key != "preset_system_prompt"}
        published = item.get("published_version")
        if isinstance(published, dict):
            published = {key: value for key, value in published.items() if key != "system_prompt"}
        public["published_version"] = published
        result.append(public)
    return result


__all__ = [
    "DEFAULT_CACHE_TTL_SECONDS",
    "EXPERIMENT_STATUSES",
    "VERSION_STATUSES",
    "PromptError",
    "PublishResult",
    "create_prompt_experiment",
    "create_prompt_version",
    "delete_prompt_experiment",
    "delete_prompt_version",
    "experiment_with_versions",
    "get_prompt_experiment",
    "get_prompt_version",
    "list_prompt_experiments",
    "list_prompt_versions",
    "prompt_experiment_public",
    "prompt_overview",
    "prompt_version_metadata",
    "prompt_version_public",
    "publish_prompt_version",
    "require_agent",
    "rollback_prompt_version",
    "start_prompt_experiment",
    "stop_prompt_experiment",
    "strip_overview_prompts",
    "update_prompt_experiment",
    "update_prompt_version",
]
