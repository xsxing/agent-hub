"""模型配置与模型列表拉取的管理端点（管理员专属 + 登录用户的只读端点）。"""

import requests as http_requests
from flask import Blueprint, jsonify, request

from .auth import AuthError, user_from_access_token
from .extensions import db
from .model_config import (
    PROVIDER_PRESETS,
    VALID_EFFORTS,
    ConfigError,
    derive_provider,
    get_config,
    get_preset,
    normalize_provider,
    preset_models,
    provider_public_list,
    public_view,
    resolve_effective,
    save_config,
    save_model_options,
    stored_model_options,
)

config_bp = Blueprint("model_config", __name__, url_prefix="/api")

_MODELS_TIMEOUT = 10.0


def _require_admin():
    """返回 None 表示通过；否则返回 (response, status) 的错误响应。"""
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return jsonify({"error": "unauthorized", "message": "需要登录"}), 401
    try:
        user = user_from_access_token(header[len("Bearer ") :].strip())
    except AuthError:
        return jsonify({"error": "unauthorized", "message": "需要登录"}), 401
    if user.role != "admin":
        return jsonify({"error": "forbidden", "message": "需要管理员权限"}), 403
    return None


def _login_user():
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        raise AuthError("缺少 Authorization: Bearer <access_token>")
    return user_from_access_token(header[len("Bearer ") :].strip())


@config_bp.get("/model-config/providers")
def model_providers():
    """登录用户可读：供应商预设目录（不含任何 Key）。"""
    try:
        _login_user()
    except AuthError:
        return jsonify({"error": "unauthorized", "message": "需要登录"}), 401
    return jsonify({"providers": provider_public_list()})


@config_bp.get("/model-config/options")
def model_options():
    """登录用户可读：当前模型与思考等级（供会话切换控件），不含任何 key。"""
    try:
        _login_user()
    except AuthError:
        return jsonify({"error": "unauthorized", "message": "需要登录"}), 401
    row = get_config()
    if row is None or not row.api_key_cipher:
        # 未配置：选项为空，前端隐藏切换控件
        return jsonify(
            {
                "models": [],
                "reasoning_effort": None,
                "provider": "custom",
                "supports_effort": True,
                "configured": False,
            }
        )
    provider_id = row.provider or derive_provider(row.base_url)
    preset = get_preset(provider_id)
    # 优先用管理员拉取并持久化的完整列表；没有则回退到当前配置的单个模型
    models = stored_model_options() or [
        {"id": row.model, "name": row.model, "effort_levels": list(VALID_EFFORTS)}
    ]
    return jsonify(
        {
            "models": models,
            # 当前全局选中的模型（列表含多个候选，第一项不一定是它）
            "model": row.model or "",
            "provider": provider_id,
            "supports_effort": preset["supports_effort"],
            "reasoning_effort": row.reasoning_effort if preset["supports_effort"] else None,
            "configured": True,
        }
    )


@config_bp.get("/model-config/current")
def model_current():
    """agent 用：合并后的生效配置（含明文 key，仅限进程内使用，不落日志）。"""
    try:
        _login_user()
    except AuthError:
        return jsonify({"error": "unauthorized", "message": "需要登录"}), 401
    return jsonify(resolve_effective())


@config_bp.get("/admin/model-config")
def get_admin_config():
    denied = _require_admin()
    if denied:
        return denied
    return jsonify(public_view())


@config_bp.post("/admin/model-config")
def save_admin_config():
    denied = _require_admin()
    if denied:
        return denied
    body = request.get_json(silent=True) or {}
    provider = body.get("provider")
    if provider is not None and (not isinstance(provider, str) or provider not in PROVIDER_PRESETS):
        return jsonify(
            {"error": "invalid_request", "message": "provider 只能是 deepseek/glm/custom"}
        ), 400
    raw_base_url = body.get("base_url")
    base_url = raw_base_url.strip() if isinstance(raw_base_url, str) else ""
    model = body.get("model")
    if not isinstance(model, str) or not model.strip():
        return jsonify({"error": "invalid_request", "message": "model 必填"}), 400
    effort = body.get("reasoning_effort")
    if effort not in (None, "", *VALID_EFFORTS):
        return jsonify(
            {"error": "invalid_request", "message": "reasoning_effort 只能是 low/high/max 或留空"}
        ), 400
    api_key = body.get("api_key")
    if api_key is not None and not isinstance(api_key, str):
        return jsonify({"error": "invalid_request", "message": "api_key 必须是字符串"}), 400
    try:
        save_config(base_url, api_key or None, model.strip(), effort or None, provider)
    except ConfigError as e:
        return jsonify({"error": "invalid_request", "message": str(e)}), 400
    db.session.commit()
    return jsonify(public_view())


@config_bp.post("/admin/model-config/test")
def test_model_config():
    """测试连接 + 拉取模型列表：按供应商预设请求 {base_url}/models，必要时用内置清单兜底。"""
    denied = _require_admin()
    if denied:
        return denied
    body = request.get_json(silent=True) or {}
    provider = body.get("provider")
    if provider is not None and (not isinstance(provider, str) or provider not in PROVIDER_PRESETS):
        return jsonify(
            {"error": "invalid_request", "message": "provider 只能是 deepseek/glm/custom"}
        ), 400
    raw_base_url = body.get("base_url")
    raw_api_key = body.get("api_key")
    if raw_api_key is not None and not isinstance(raw_api_key, str):
        return jsonify({"error": "invalid_request", "message": "api_key 必须是字符串"}), 400
    base_url = raw_base_url.strip().rstrip("/") if isinstance(raw_base_url, str) else ""
    try:
        provider_id, resolved_base_url = normalize_provider(provider, base_url)
    except ConfigError as e:
        return jsonify({"error": "invalid_request", "message": str(e)}), 400
    api_key = raw_api_key.strip() if isinstance(raw_api_key, str) else ""
    if not api_key:
        # 允许用已存的 key 测试
        row = get_config()
        from .model_config import decrypt_api_key

        api_key = decrypt_api_key(row.api_key_cipher) if row else ""
    if not api_key:
        return jsonify({"error": "invalid_request", "message": "请先填写 API Key"}), 400

    try:
        response = http_requests.get(
            f"{resolved_base_url}/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=_MODELS_TIMEOUT,
        )
    except http_requests.RequestException:
        return jsonify(
            {"error": "mcp_unavailable", "message": "连不上模型供应商，请检查 base_url 或网络"}
        ), 502

    # Key 无效：明确报错，绝不兜底
    if response.status_code in (401, 403):
        return jsonify({"error": "invalid_key", "message": "密钥无效或无权限"}), 401

    preset = get_preset(provider_id)
    source = "remote"
    models: list[dict] = []
    if response.status_code in (404, 405):
        # 供应商不提供 /models：用内置清单兜底（custom 没有清单则报错）
        models = preset_models(provider_id)
        if not models:
            return jsonify(
                {
                    "error": "mcp_unavailable",
                    "message": "供应商未提供模型列表，请检查 base_url 或改用预设供应商",
                }
            ), 502
        source = "preset"
    elif response.status_code != 200:
        return jsonify(
            {
                "error": "mcp_unavailable",
                "message": f"供应商返回异常状态（HTTP {response.status_code}）",
            }
        ), 502
    else:
        try:
            data = response.json().get("data") or []
        except ValueError:
            return jsonify({"error": "mcp_unavailable", "message": "供应商响应格式异常"}), 502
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
                }
            )
        # 200 但空列表：同样等于拿不到模型，有内置清单就兜底
        if not models and preset["fallback_models"]:
            models = preset_models(provider_id)
            source = "preset"

    # 持久化：非管理员、或刷新页面后，会话切换控件仍能拿到完整列表
    save_model_options(models)
    return jsonify({"models": models, "source": source})
