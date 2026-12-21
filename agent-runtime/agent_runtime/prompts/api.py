"""提示词版本、发布、回滚与 A/B 实验管理 API。

路由前缀 ``/api``：

- 管理员：``/api/admin/prompts...``（列表/版本 CRUD/发布/回滚/实验 CRUD/启停）；
- 登录用户只读：``/api/prompts`` 与 ``/api/prompts/{agent_name}``（仅元数据，不含提示词正文）。

写操作成功后写入 ``audit_logs``（``prompt.*`` 动作），并立即失效对应 agent 的
运行时提示词缓存，使发布/回滚/实验启停尽快生效。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, NoReturn

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from ..audit import record_audit
from ..extensions import get_session
from . import service
from .service import PromptError


def _raise_http(exc: PromptError) -> NoReturn:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


def _actor_type(request: Request) -> str:
    return "api_key" if getattr(request.state, "auth_type", "jwt") == "api_key" else "user"


async def _audit(
    session: AsyncSession,
    request: Request,
    user: dict[str, Any],
    *,
    action: str,
    resource_type: str,
    resource_id: str | int | None,
    detail: dict[str, Any] | None = None,
) -> None:
    record_audit(
        session,
        user_id=user.get("id"),
        actor_type=_actor_type(request),
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        detail=detail,
    )
    await session.commit()


def _invalidate(request: Request, agent_name: str) -> None:
    resolver = getattr(request.app.state, "prompt_resolver", None)
    if resolver is not None:
        resolver.invalidate(agent_name)


def _version_detail(row: Any) -> dict[str, Any]:
    return {"agent_name": row.agent_name, "version": row.version, "version_id": row.id}


class PromptVersionCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    system_prompt: str | None = None
    # 兼容常见别名：正文也可通过 prompt / content / prompt_text 传入。
    prompt: str | None = None
    content: str | None = None
    prompt_text: str | None = None
    from_preset: bool = False
    source: str | None = None
    notes: str | None = None
    label: str | None = None

    def resolved_text(self) -> str | None:
        for candidate in (self.system_prompt, self.prompt, self.content, self.prompt_text):
            if candidate is not None:
                return candidate
        return None


class PromptVersionUpdateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    system_prompt: str | None = None
    prompt: str | None = None
    content: str | None = None
    prompt_text: str | None = None
    notes: str | None = None
    label: str | None = None

    def resolved_changes(self) -> dict[str, Any]:
        changes: dict[str, Any] = {}
        for alias in ("system_prompt", "prompt", "content", "prompt_text"):
            if alias in self.model_fields_set and "system_prompt" not in changes:
                changes["system_prompt"] = getattr(self, alias)
        for key in ("notes", "label"):
            if key in self.model_fields_set:
                changes[key] = getattr(self, key)
        return changes


class RollbackBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int


class PromptExperimentCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    variant_a_version_id: int | None = None
    variant_b_version_id: int | None = None
    variant_a_version: int | None = None
    variant_b_version: int | None = None
    traffic_b_percent: int = 50
    traffic_percent: int | None = None


class PromptExperimentUpdateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    variant_a_version_id: int | None = None
    variant_b_version_id: int | None = None
    variant_a_version: int | None = None
    variant_b_version: int | None = None
    traffic_b_percent: int | None = None
    traffic_percent: int | None = None


def _from_preset(body: PromptVersionCreateBody) -> bool:
    if body.from_preset:
        return True
    if isinstance(body.source, str):
        source = body.source.strip().lower()
        if source == "preset":
            return True
        if source and source not in ("text", "custom", "prompt"):
            raise PromptError(400, "invalid_request", "source 只能是 preset 或 text")
    return False


def build_prompts_router(
    get_current_user: Callable[..., Awaitable[dict[str, Any]]],
    get_admin_user: Callable[..., Awaitable[dict[str, Any]]],
) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["prompts"])

    async def _overview(session: AsyncSession) -> list[dict[str, Any]]:
        return await service.prompt_overview(session)

    # ------------------------------------------------------------------
    # 管理员：总览与版本管理
    # ------------------------------------------------------------------

    @router.get("/admin/prompts")
    async def admin_prompts_overview(
        _admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        return {"agents": await _overview(session)}

    @router.get("/admin/prompts/{agent_name}/versions")
    async def admin_prompt_versions(
        agent_name: str,
        _admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        try:
            rows = await service.list_prompt_versions(session, agent_name)
        except PromptError as exc:
            _raise_http(exc)
        return [service.prompt_version_public(row) for row in rows]

    @router.post("/admin/prompts/{agent_name}/versions")
    async def admin_prompt_version_create(
        agent_name: str,
        request: Request,
        body: PromptVersionCreateBody | None = Body(default=None),
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        payload = body or PromptVersionCreateBody()
        try:
            from_preset = _from_preset(payload)
            row = await service.create_prompt_version(
                session,
                agent_name,
                system_prompt=payload.resolved_text(),
                from_preset=from_preset,
                notes=payload.notes,
                label=payload.label,
                created_by=admin.get("id"),
            )
        except PromptError as exc:
            _raise_http(exc)
        _invalidate(request, agent_name)
        await _audit(
            session,
            request,
            admin,
            action="prompt.version_created",
            resource_type="prompt_version",
            resource_id=f"{agent_name}:{row.version}",
            detail={
                **_version_detail(row),
                "from_preset": from_preset,
                "label": row.label,
                "notes": row.notes,
            },
        )
        return service.prompt_version_public(row)

    @router.patch("/admin/prompts/{agent_name}/versions/{version}")
    async def admin_prompt_version_update(
        agent_name: str,
        version: int,
        request: Request,
        body: PromptVersionUpdateBody,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        changes = body.resolved_changes()
        try:
            row = await service.update_prompt_version(session, agent_name, version, changes)
        except PromptError as exc:
            _raise_http(exc)
        _invalidate(request, agent_name)
        await _audit(
            session,
            request,
            admin,
            action="prompt.version_updated",
            resource_type="prompt_version",
            resource_id=f"{agent_name}:{version}",
            detail={**_version_detail(row), "fields": sorted(changes.keys())},
        )
        return service.prompt_version_public(row)

    @router.delete("/admin/prompts/{agent_name}/versions/{version}")
    async def admin_prompt_version_delete(
        agent_name: str,
        version: int,
        request: Request,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        try:
            row = await service.get_prompt_version(session, agent_name, version)
            deleted_id = await service.delete_prompt_version(session, agent_name, version)
        except PromptError as exc:
            _raise_http(exc)
        _invalidate(request, agent_name)
        await _audit(
            session,
            request,
            admin,
            action="prompt.version_deleted",
            resource_type="prompt_version",
            resource_id=f"{agent_name}:{version}",
            detail={**_version_detail(row), "deleted_id": deleted_id},
        )
        return {"deleted": deleted_id, "agent_name": agent_name, "version": version}

    async def _publish_version(
        agent_name: str,
        version: int,
        request: Request,
        admin: dict[str, Any],
        session: AsyncSession,
        *,
        action: str,
    ):
        try:
            result = await service.publish_prompt_version(session, agent_name, version)
        except PromptError as exc:
            _raise_http(exc)
        _invalidate(request, agent_name)
        detail: dict[str, Any] = {
            **_version_detail(result.version),
            "previous_published_version": result.previous_published_version,
        }
        if result.stopped_experiment_id is not None:
            detail["stopped_experiment_id"] = result.stopped_experiment_id
        await _audit(
            session,
            request,
            admin,
            action=action,
            resource_type="prompt_version",
            resource_id=f"{agent_name}:{version}",
            detail=detail,
        )
        return service.prompt_version_public(result.version)

    @router.post("/admin/prompts/{agent_name}/versions/{version}/publish")
    async def admin_prompt_version_publish(
        agent_name: str,
        version: int,
        request: Request,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        return await _publish_version(
            agent_name,
            version,
            request,
            admin,
            session,
            action="prompt.version_published",
        )

    @router.post("/admin/prompts/{agent_name}/versions/{version}/rollback")
    async def admin_prompt_version_rollback(
        agent_name: str,
        version: int,
        request: Request,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        try:
            result = await service.rollback_prompt_version(session, agent_name, version)
        except PromptError as exc:
            _raise_http(exc)
        _invalidate(request, agent_name)
        detail: dict[str, Any] = {
            **_version_detail(result.version),
            "previous_published_version": result.previous_published_version,
        }
        if result.stopped_experiment_id is not None:
            detail["stopped_experiment_id"] = result.stopped_experiment_id
        await _audit(
            session,
            request,
            admin,
            action="prompt.version_rollback",
            resource_type="prompt_version",
            resource_id=f"{agent_name}:{version}",
            detail=detail,
        )
        return service.prompt_version_public(result.version)

    @router.post("/admin/prompts/{agent_name}/rollback")
    async def admin_prompt_rollback(
        agent_name: str,
        request: Request,
        body: RollbackBody,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        return await admin_prompt_version_rollback(
            agent_name,
            body.version,
            request,
            admin,
            session,
        )

    # ------------------------------------------------------------------
    # 管理员：A/B 实验管理
    # ------------------------------------------------------------------

    @router.get("/admin/prompts/{agent_name}/experiments")
    async def admin_prompt_experiments(
        agent_name: str,
        status: str | None = Query(default=None),
        _admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        try:
            return await service.list_prompt_experiments(session, agent_name, status=status)
        except PromptError as exc:
            _raise_http(exc)

    @router.get("/admin/prompts/{agent_name}/experiments/{experiment_id}")
    async def admin_prompt_experiment_get(
        agent_name: str,
        experiment_id: int,
        _admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        try:
            row = await service.get_prompt_experiment(session, agent_name, experiment_id)
            return await service.experiment_with_versions(session, row)
        except PromptError as exc:
            _raise_http(exc)

    @router.post("/admin/prompts/{agent_name}/experiments")
    async def admin_prompt_experiment_create(
        agent_name: str,
        request: Request,
        body: PromptExperimentCreateBody,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        traffic = (
            body.traffic_b_percent
            if "traffic_b_percent" in body.model_fields_set or body.traffic_percent is None
            else body.traffic_percent
        )
        try:
            row = await service.create_prompt_experiment(
                session,
                agent_name,
                name=body.name,
                variant_a_version_id=body.variant_a_version_id,
                variant_b_version_id=body.variant_b_version_id,
                variant_a_version=body.variant_a_version,
                variant_b_version=body.variant_b_version,
                traffic_b_percent=traffic,
                created_by=admin.get("id"),
            )
        except PromptError as exc:
            _raise_http(exc)
        _invalidate(request, agent_name)
        payload = await service.experiment_with_versions(session, row)
        await _audit(
            session,
            request,
            admin,
            action="prompt.experiment_created",
            resource_type="prompt_experiment",
            resource_id=row.id,
            detail={
                "agent_name": agent_name,
                "experiment_id": row.id,
                "name": row.name,
                "variant_a_version_id": row.variant_a_version_id,
                "variant_b_version_id": row.variant_b_version_id,
                "traffic_b_percent": row.traffic_b_percent,
            },
        )
        return payload

    @router.patch("/admin/prompts/{agent_name}/experiments/{experiment_id}")
    async def admin_prompt_experiment_update(
        agent_name: str,
        experiment_id: int,
        request: Request,
        body: PromptExperimentUpdateBody,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        changes: dict[str, Any] = {}
        for key in body.model_fields_set:
            if key == "traffic_percent":
                if "traffic_b_percent" not in body.model_fields_set:
                    changes["traffic_b_percent"] = body.traffic_percent
                continue
            if key in (
                "name",
                "traffic_b_percent",
                "variant_a_version_id",
                "variant_b_version_id",
                "variant_a_version",
                "variant_b_version",
            ):
                changes[key] = getattr(body, key)
        try:
            row = await service.update_prompt_experiment(
                session, agent_name, experiment_id, changes
            )
        except PromptError as exc:
            _raise_http(exc)
        _invalidate(request, agent_name)
        payload = await service.experiment_with_versions(session, row)
        await _audit(
            session,
            request,
            admin,
            action="prompt.experiment_updated",
            resource_type="prompt_experiment",
            resource_id=row.id,
            detail={
                "agent_name": agent_name,
                "experiment_id": row.id,
                "fields": sorted(changes.keys()),
            },
        )
        return payload

    @router.delete("/admin/prompts/{agent_name}/experiments/{experiment_id}")
    async def admin_prompt_experiment_delete(
        agent_name: str,
        experiment_id: int,
        request: Request,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        try:
            deleted_id = await service.delete_prompt_experiment(session, agent_name, experiment_id)
        except PromptError as exc:
            _raise_http(exc)
        _invalidate(request, agent_name)
        await _audit(
            session,
            request,
            admin,
            action="prompt.experiment_deleted",
            resource_type="prompt_experiment",
            resource_id=deleted_id,
            detail={"agent_name": agent_name, "experiment_id": deleted_id},
        )
        return {"deleted": deleted_id}

    @router.post("/admin/prompts/{agent_name}/experiments/{experiment_id}/start")
    async def admin_prompt_experiment_start(
        agent_name: str,
        experiment_id: int,
        request: Request,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        try:
            row = await service.start_prompt_experiment(session, agent_name, experiment_id)
        except PromptError as exc:
            _raise_http(exc)
        _invalidate(request, agent_name)
        payload = await service.experiment_with_versions(session, row)
        await _audit(
            session,
            request,
            admin,
            action="prompt.experiment_started",
            resource_type="prompt_experiment",
            resource_id=row.id,
            detail={
                "agent_name": agent_name,
                "experiment_id": row.id,
                "name": row.name,
                "variant_a_version_id": row.variant_a_version_id,
                "variant_b_version_id": row.variant_b_version_id,
                "traffic_b_percent": row.traffic_b_percent,
            },
        )
        return payload

    @router.post("/admin/prompts/{agent_name}/experiments/{experiment_id}/stop")
    async def admin_prompt_experiment_stop(
        agent_name: str,
        experiment_id: int,
        request: Request,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        try:
            row = await service.stop_prompt_experiment(session, agent_name, experiment_id)
        except PromptError as exc:
            _raise_http(exc)
        _invalidate(request, agent_name)
        payload = await service.experiment_with_versions(session, row)
        await _audit(
            session,
            request,
            admin,
            action="prompt.experiment_stopped",
            resource_type="prompt_experiment",
            resource_id=row.id,
            detail={"agent_name": agent_name, "experiment_id": row.id, "name": row.name},
        )
        return payload

    # ------------------------------------------------------------------
    # 登录用户只读（仅元数据）
    # ------------------------------------------------------------------

    @router.get("/prompts")
    async def prompts_overview(
        _user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        items = await _overview(session)
        return {"agents": service.strip_overview_prompts(items)}

    @router.get("/prompts/{agent_name}")
    async def prompt_overview_for_agent(
        agent_name: str,
        _user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        items = service.strip_overview_prompts(await _overview(session))
        item = next((entry for entry in items if entry["agent_name"] == agent_name), None)
        if item is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"agent {agent_name} 不存在"},
            )
        return item

    return router


__all__ = ["build_prompts_router"]
