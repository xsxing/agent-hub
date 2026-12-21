"""模型配置与模型列表拉取的管理端点（管理员专属 + 登录用户的只读端点）。

上游 ``{base_url}/models`` 通过应用级共享的 ``httpx.AsyncClient`` 请求
（在 lifespan 中创建与关闭；未运行 lifespan 时按需创建），不使用同步 requests。
"""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from .audit import record_audit
from .auth import get_current_user, require_admin
from .errors import api_error, invalid_request
from .extensions import get_session
from .model_config import (
    PROVIDER_PRESETS,
    VALID_EFFORTS,
    decrypt_api_key,
    derive_provider,
    get_config,
    get_preset,
    model_context_window,
    normalize_provider,
    parse_context_window,
    parse_fallback_models,
    preset_models,
    provider_public_list,
    public_view,
    resolve_effective,
    rotate_api_key,
    save_config,
    save_model_options,
    stored_model_options,
)
from .models import User

router = APIRouter(prefix="/api", tags=["model-config"])

_MODELS_TIMEOUT = 10.0


def get_http_client(request: Request) -> httpx.AsyncClient:
    """取应用级共享客户端；lifespan 未运行时在首次使用时创建。"""
    client = getattr(request.app.state, "http_client", None)
    if client is None:
        client = httpx.AsyncClient()
        request.app.state.http_client = client
    return client


async def _fetch_models(client: httpx.AsyncClient, base_url: str, api_key: str) -> httpx.Response:
    """请求供应商模型列表（测试可 monkeypatch 本函数）。"""
    return await client.get(
        f"{base_url}/models",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=_MODELS_TIMEOUT,
    )


async def _json_object(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _merge_preset_models(models: list[dict], provider_id: str) -> list[dict]:
    """用内置清单补充供应商漏掉的已知模型；同 id 保留原条目与顺序。

    DeepSeek 的 ``/models`` 不返回 ``deepseek-reasoner``，但该模型可正常调用；
    补齐后设置页与会话模型切换控件才能选到它。
    """
    merged = list(models)
    seen = {str(item.get("id")) for item in merged if isinstance(item, dict) and item.get("id")}
    for item in preset_models(provider_id):
        model_id = item.get("id")
        if model_id and model_id not in seen:
            merged.append(item)
            seen.add(model_id)
    return merged


@router.get("/model-config/providers")
async def model_providers(_user=Depends(get_current_user)) -> dict:
    """登录用户可读：供应商预设目录（不含任何 Key）。"""
    return {"providers": provider_public_list()}


def _fallback_models_of(row) -> list[str]:
    """从配置行解析已保存的备用模型列表；损坏时返回空列表。"""
    if not row.fallback_models:
        return []
    try:
        parsed = parse_fallback_models(row.fallback_models, row.model or "")
    except Exception:  # noqa: BLE001 - 已保存数据损坏时按无备用模型处理
        return []
    return parsed


@router.get("/model-config/options")
async def model_options(
    _user=Depends(get_current_user), session: AsyncSession = Depends(get_session)
) -> dict:
    """登录用户可读：当前模型与思考等级（供会话切换控件），不含任何 key。"""
    row = await get_config(session)
    if row is None or not row.api_key_cipher:
        # 未配置：选项为空，前端隐藏切换控件
        return {
            "models": [],
            "reasoning_effort": None,
            "provider": "custom",
            "supports_effort": True,
            "configured": False,
            "fallback_models": [],
        }
    provider_id = row.provider or derive_provider(row.base_url)
    preset = get_preset(provider_id)
    # 优先用管理员拉取并持久化的完整列表；没有则回退到当前配置的单个模型。
    # 历史保存的列表可能缺少后加的已知模型（如 deepseek-reasoner），这里补齐。
    models = _merge_preset_models(
        await stored_model_options(session)
        or [{"id": row.model, "name": row.model, "effort_levels": list(VALID_EFFORTS)}],
        provider_id,
    )
    return {
        "models": models,
        # 当前全局选中的模型（列表含多个候选，第一项不一定是它）
        "model": row.model or "",
        "provider": provider_id,
        "supports_effort": preset["supports_effort"],
        "reasoning_effort": row.reasoning_effort if preset["supports_effort"] else None,
        "configured": True,
        "fallback_models": _fallback_models_of(row),
    }


@router.get("/model-config/current")
async def model_current(
    _user=Depends(get_current_user), session: AsyncSession = Depends(get_session)
) -> dict:
    """agent 用：合并后的生效配置（含明文 key，仅限进程内使用，不落日志）。"""
    return await resolve_effective(session)


@router.get("/admin/model-config")
async def get_admin_config(
    _admin=Depends(require_admin), session: AsyncSession = Depends(get_session)
) -> dict:
    return await public_view(session)


@router.post("/admin/model-config")
async def save_admin_config(
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    body = await _json_object(request)
    provider = body.get("provider")
    if provider is not None and (not isinstance(provider, str) or provider not in PROVIDER_PRESETS):
        raise invalid_request("provider 只能是 deepseek/glm/custom")
    raw_base_url = body.get("base_url")
    base_url = raw_base_url.strip() if isinstance(raw_base_url, str) else ""
    model = body.get("model")
    if not isinstance(model, str) or not model.strip():
        raise invalid_request("model 必填")
    effort = body.get("reasoning_effort")
    if effort not in (None, "", *VALID_EFFORTS):
        raise invalid_request("reasoning_effort 只能是 low/high/max 或留空")
    api_key = body.get("api_key")
    if api_key is not None and not isinstance(api_key, str):
        raise invalid_request("api_key 必须是字符串")
    secondary_api_key = body.get("secondary_api_key")
    if secondary_api_key is not None and not isinstance(secondary_api_key, str):
        raise invalid_request("secondary_api_key 必须是字符串")
    context_window = parse_context_window(body.get("context_window"))
    fallback_models = body.get("fallback_models")
    parse_fallback_models(fallback_models, model.strip())
    row = await save_config(
        session,
        base_url,
        api_key or None,
        model.strip(),
        effort or None,
        provider,
        context_window,
        fallback_models,
        secondary_api_key=secondary_api_key or None,
    )
    record_audit(
        session,
        user_id=admin.id,
        action="model_config.saved",
        resource_type="model_config",
        resource_id=row.id,
        detail={
            "provider": row.provider,
            "base_url": row.base_url,
            "model": row.model,
            "reasoning_effort": row.reasoning_effort,
            "context_window": row.context_window,
            "primary_key_updated": bool(api_key),
            "secondary_key_updated": bool(secondary_api_key),
        },
    )
    await session.commit()
    return await public_view(session)


@router.post("/admin/model-config/rotate-key")
async def rotate_model_config_key(
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """无停机轮换：提升备用 Key（或写入新 Key 并清空备用），不返回明文。"""
    body = await _json_object(request)
    new_api_key = body.get("new_api_key")
    if new_api_key is None:
        new_api_key = body.get("api_key")
    if new_api_key is not None and not isinstance(new_api_key, str):
        raise invalid_request("new_api_key 必须是字符串")
    row, method = await rotate_api_key(session, new_api_key=new_api_key)
    record_audit(
        session,
        user_id=admin.id,
        action="model_config.key_rotated",
        resource_type="model_config",
        resource_id=row.id,
        detail={"method": method},
    )
    await session.commit()
    return await public_view(session)


@router.post("/admin/model-config/test")
async def test_model_config(
    request: Request,
    _admin=Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """测试连接 + 拉取模型列表：按供应商预设请求 {base_url}/models，必要时用内置清单兜底。"""
    body = await _json_object(request)
    provider = body.get("provider")
    if provider is not None and (not isinstance(provider, str) or provider not in PROVIDER_PRESETS):
        raise invalid_request("provider 只能是 deepseek/glm/custom")
    raw_base_url = body.get("base_url")
    raw_api_key = body.get("api_key")
    if raw_api_key is not None and not isinstance(raw_api_key, str):
        raise invalid_request("api_key 必须是字符串")
    base_url = raw_base_url.strip().rstrip("/") if isinstance(raw_base_url, str) else ""
    provider_id, resolved_base_url = normalize_provider(provider, base_url)
    api_key = raw_api_key.strip() if isinstance(raw_api_key, str) else ""
    if not api_key:
        # 允许用已存的 key 测试
        row = await get_config(session)
        api_key = decrypt_api_key(row.api_key_cipher) if row else ""
    if not api_key:
        raise invalid_request("请先填写 API Key")

    try:
        response = await _fetch_models(get_http_client(request), resolved_base_url, api_key)
    except httpx.HTTPError:
        raise api_error(
            502, "mcp_unavailable", "连不上模型供应商，请检查 base_url 或网络"
        ) from None

    # Key 无效：明确报错，绝不兜底
    if response.status_code in (401, 403):
        raise api_error(401, "invalid_key", "密钥无效或无权限")

    preset = get_preset(provider_id)
    source = "remote"
    models: list[dict] = []
    if response.status_code in (404, 405):
        # 供应商不提供 /models：用内置清单兜底（custom 没有清单则报错）
        models = preset_models(provider_id)
        if not models:
            raise api_error(
                502, "mcp_unavailable", "供应商未提供模型列表，请检查 base_url 或改用预设供应商"
            )
        source = "preset"
    elif response.status_code != 200:
        raise api_error(
            502, "mcp_unavailable", f"供应商返回异常状态（HTTP {response.status_code}）"
        )
    else:
        try:
            data = response.json().get("data") or []
        except ValueError:
            raise api_error(502, "mcp_unavailable", "供应商响应格式异常") from None
        for item in data:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            effort = item.get("effort") or {}
            models.append(
                {
                    "id": item["id"],
                    "name": item.get("name") or item["id"],
                    # effort 是供应商扩展字段，缺失时前端退化为固定三档
                    "effort_levels": (
                        effort.get("supported_levels") if isinstance(effort, dict) else None
                    ),
                    # 供应商 /models 的 context_window 优先，缺失时按已知模型兜底
                    "context_window": model_context_window(item["id"], item),
                }
            )
        # 200 但空列表：同样等于拿不到模型，有内置清单就兜底
        if not models and preset["fallback_models"]:
            models = preset_models(provider_id)
            source = "preset"

    # 供应商 /models 可能漏掉已知模型（DeepSeek 不返回 deepseek-reasoner），
    # 用内置清单补齐；同 id 的供应商条目优先，不覆盖。
    models = _merge_preset_models(models, provider_id)

    # 持久化：非管理员、或刷新页面后，会话切换控件仍能拿到完整列表
    await save_model_options(session, models)
    return {"models": models, "source": source}
