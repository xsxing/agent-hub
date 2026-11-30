"""Memory 管理 REST API（``/api/memories``，FastAPI APIRouter）。

挂载方式与 knowledge/skills 路由一致：由 app.py 在 ``include_router`` 时注入
``dependencies=[Depends(get_current_user)]``，``get_current_user`` 会把用户写入
``request.state.user``；本模块的 :func:`current_memory_user` 只读取该状态，避免
与 app.py 形成循环导入。``MemoryService`` 由 ``app.state.memory_service`` 提供。

错误契约与现有服务一致：``detail = {"code": ..., "message": ...}``。
"""

from __future__ import annotations

from typing import NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .service import MemoryError, MemoryService

router = APIRouter(prefix="/api/memories", tags=["memories"])


def _error(status_code: int, code: str, message: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail={"code": code, "message": message})


async def current_memory_user(request: Request) -> dict:
    """从 app 的 ``get_current_user`` 依赖写入的 request.state 读取当前用户。

    单独挂载路由的测试可覆盖本依赖；生产由 app.py 统一鉴权。
    """
    user = getattr(request.state, "user", None)
    if not isinstance(user, dict) or user.get("id") is None:
        _error(401, "unauthorized", "未认证或令牌无效")
    return user


def get_memory_service(request: Request) -> MemoryService:
    service = getattr(request.app.state, "memory_service", None)
    if service is None:
        _error(503, "memory_unavailable", "记忆服务尚未配置")
    return service


def _map_error(exc: MemoryError) -> HTTPException:
    return HTTPException(
        status_code=exc.status,
        detail={"code": exc.code, "message": str(exc)},
    )


class CreateMemoryBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: str = "fact"
    content: str = Field(min_length=1, max_length=1000)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source_session_id: str | None = None
    source_run_id: str | None = None


class UpdateMemoryBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: str | None = None
    content: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    status: str | None = None

    def fields(self) -> dict:
        return {key: value for key, value in self.model_dump().items() if value is not None}


class MemorySettingsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: StrictBool


@router.get("/settings")
async def get_memory_settings_endpoint(
    request: Request,
    user: dict = Depends(current_memory_user),
    service: MemoryService = Depends(get_memory_service),
):
    settings = await service.get_settings(user["id"])
    return {
        "enabled": settings.enabled,
        "updated_at": settings.updated_at.isoformat() if settings.updated_at else None,
    }


@router.patch("/settings")
async def update_memory_settings_endpoint(
    body: MemorySettingsBody,
    request: Request,
    user: dict = Depends(current_memory_user),
    service: MemoryService = Depends(get_memory_service),
):
    settings = await service.update_settings(user["id"], body.enabled)
    return {"enabled": settings.enabled}


@router.get("")
async def list_memories_endpoint(
    request: Request,
    status: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(current_memory_user),
    service: MemoryService = Depends(get_memory_service),
):
    try:
        items, total = await service.list_memories(
            user["id"],
            status=status,
            kind=kind,
            query=q,
            limit=limit,
            offset=offset,
        )
    except MemoryError as exc:
        raise _map_error(exc) from None
    return {
        "items": [item.to_payload() for item in items],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("", status_code=201)
async def create_memory_endpoint(
    body: CreateMemoryBody,
    request: Request,
    user: dict = Depends(current_memory_user),
    service: MemoryService = Depends(get_memory_service),
):
    try:
        record = await service.create_memory(
            user["id"],
            kind=body.kind,
            content=body.content,
            confidence=body.confidence,
            source_session_id=body.source_session_id,
            source_run_id=body.source_run_id,
        )
    except MemoryError as exc:
        raise _map_error(exc) from None
    return record.to_payload()


@router.get("/{memory_id}")
async def get_memory_endpoint(
    memory_id: str,
    request: Request,
    user: dict = Depends(current_memory_user),
    service: MemoryService = Depends(get_memory_service),
):
    try:
        record = await service.get_memory(user["id"], memory_id)
    except MemoryError as exc:
        raise _map_error(exc) from None
    return record.to_payload()


@router.patch("/{memory_id}")
async def update_memory_endpoint(
    memory_id: str,
    body: UpdateMemoryBody,
    request: Request,
    user: dict = Depends(current_memory_user),
    service: MemoryService = Depends(get_memory_service),
):
    try:
        record = await service.update_memory(user["id"], memory_id, **body.fields())
    except MemoryError as exc:
        raise _map_error(exc) from None
    return record.to_payload()


@router.post("/{memory_id}/disable")
async def disable_memory_endpoint(
    memory_id: str,
    request: Request,
    user: dict = Depends(current_memory_user),
    service: MemoryService = Depends(get_memory_service),
):
    try:
        record = await service.disable_memory(user["id"], memory_id)
    except MemoryError as exc:
        raise _map_error(exc) from None
    return record.to_payload()


@router.post("/{memory_id}/enable")
async def enable_memory_endpoint(
    memory_id: str,
    request: Request,
    user: dict = Depends(current_memory_user),
    service: MemoryService = Depends(get_memory_service),
):
    try:
        record = await service.enable_memory(user["id"], memory_id)
    except MemoryError as exc:
        raise _map_error(exc) from None
    return record.to_payload()


@router.delete("/{memory_id}")
async def delete_memory_endpoint(
    memory_id: str,
    request: Request,
    user: dict = Depends(current_memory_user),
    service: MemoryService = Depends(get_memory_service),
):
    try:
        await service.delete_memory(user["id"], memory_id)
    except MemoryError as exc:
        raise _map_error(exc) from None
    return {"deleted": True}
