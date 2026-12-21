"""全局模型配置：单行存储 + Fernet 加密的 API key + 读取/脱敏。

密钥从 JWT_SECRET 派生（SHA-256 → urlsafe base64）；JWT_SECRET 轮换后
旧密文解不开，按"未设置"处理并记日志（用户需重新保存配置）。
"""

import base64
import hashlib
import json
import logging
import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .errors import invalid_request
from .models import ModelConfig
from .settings import get_jwt_secret

logger = logging.getLogger(__name__)

# reasoning_effort 的合法值；空串/None 表示用模型默认
VALID_EFFORTS = ("low", "high", "max")


def parse_fallback_models(value: Any, primary_model: str) -> list[str]:
    """校验并归一化备用模型列表。

    接受 None/"" → []；接受 list 或 JSON 数组字符串；每项必须是非空字符串。
    去重并排除主模型；超过 3 个抛 400 invalid_request。
    """
    if value is None or value == "":
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise invalid_request("fallback_models 必须是字符串数组") from None
    if not isinstance(value, list):
        raise invalid_request("fallback_models 必须是字符串数组")
    primary = (primary_model or "").strip()
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise invalid_request("fallback_models 每项必须是非空字符串")
        name = item.strip()
        if name == primary or name in seen:
            continue
        seen.add(name)
        cleaned.append(name)
    if len(cleaned) > 3:
        raise invalid_request("fallback_models 最多 3 个")
    return cleaned


def _stored_fallback_models(row: ModelConfig) -> list[str]:
    """读取已保存的备用模型列表；缺失/损坏时返回空列表。"""
    if not row.fallback_models:
        return []
    try:
        data = json.loads(row.fallback_models)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, str) and item.strip()]


def parse_context_window(value: Any) -> int | None:
    """校验可选的上下文窗口：None/空串 → None，其余必须是正整数。

    接受 JSON 数字或纯数字字符串（表单/前端兼容）；bool、浮点数、负数和 0
    都按非法值拒绝，避免把错误窗口带进压缩预算。
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise invalid_request("context_window 必须是正整数或留空")
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if not raw.isdigit():
            raise invalid_request("context_window 必须是正整数或留空")
        value = int(raw)
    if not isinstance(value, int) or value <= 0:
        raise invalid_request("context_window 必须是正整数或留空")
    return value


# 供应商预设：后端单一来源。fallback_models 用于供应商 /models 不可用时的兜底。
PROVIDER_PRESETS: dict[str, dict] = {
    "deepseek": {
        "name": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "supports_effort": True,
        "fallback_models": [
            "deepseek-chat",
            "deepseek-reasoner",
            "deepseek-flash",
            "deepseek-v4-pro",
        ],
        "fallback_efforts": list(VALID_EFFORTS),
    },
    "glm": {
        "name": "GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "supports_effort": False,
        "fallback_models": ["glm-4.6", "glm-4.5", "glm-4.5-air"],
        "fallback_efforts": None,
    },
    "custom": {
        "name": "自定义",
        "base_url": "",
        "supports_effort": True,
        "fallback_models": [],
        "fallback_efforts": None,
    },
}


# 已知模型的上下文窗口（token）；供应商 /models 未提供时兜底。
MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    "deepseek-chat": 131_072,
    "deepseek-reasoner": 131_072,
    "deepseek-flash": 131_072,
    "deepseek-v4-pro": 131_072,
    "glm-4.6": 200_000,
    "glm-4.5": 131_072,
    "glm-4.5-air": 131_072,
}


def model_context_window(model_id: str | None, item: dict | None = None) -> int | None:
    """从供应商 /models 条目解析上下文窗口；缺失时按已知模型兜底。

    兼容 ``context_window`` / ``context_length`` / ``max_context_length`` /
    ``max_input_tokens`` 等常见 OpenAI 兼容扩展字段；只接受正整数。
    """
    payload = item if isinstance(item, dict) else {}
    for key in ("context_window", "context_length", "max_context_length", "max_input_tokens"):
        value = payload.get(key)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, float)):
            parsed = int(value)
        elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
            parsed = int(value.strip())
        else:
            continue
        if parsed > 0:
            return parsed
    return MODEL_CONTEXT_WINDOWS.get(str(model_id or "").strip())


def _apply_preset_overrides() -> None:
    """测试/代理用：用 PROVIDER_PRESET_BASE_URLS（JSON）覆盖预设 base_url。"""
    raw = os.environ.get("PROVIDER_PRESET_BASE_URLS")
    if not raw:
        return
    try:
        overrides = json.loads(raw)
    except ValueError:
        logger.warning("PROVIDER_PRESET_BASE_URLS 不是合法 JSON，忽略")
        return
    if not isinstance(overrides, dict):
        return
    for provider_id, url in overrides.items():
        if (
            provider_id in PROVIDER_PRESETS
            and provider_id != "custom"
            and isinstance(url, str)
            and url.strip()
        ):
            PROVIDER_PRESETS[provider_id]["base_url"] = url.strip().rstrip("/")


_apply_preset_overrides()


def _normalize_base_url(base_url: str | None) -> str:
    return (base_url or "").strip().rstrip("/").lower()


def derive_provider(base_url: str | None) -> str:
    """按 base_url 识别预设；匹配不到返回 custom。允许 /v1 这类子路径。"""
    url = _normalize_base_url(base_url)
    if not url:
        return "custom"
    for provider_id, preset in PROVIDER_PRESETS.items():
        if provider_id == "custom":
            continue
        preset_url = _normalize_base_url(preset["base_url"])
        if url == preset_url or url.startswith(preset_url + "/"):
            return provider_id
    return "custom"


def get_preset(provider_id: str | None) -> dict:
    """按 id 取预设；未知/空按 custom 处理。"""
    return PROVIDER_PRESETS.get(provider_id or "custom", PROVIDER_PRESETS["custom"])


def provider_public_list() -> list[dict]:
    """前端可读的预设目录（不含任何秘密）。"""
    return [
        {
            "id": provider_id,
            "name": preset["name"],
            "base_url": preset["base_url"],
            "supports_effort": preset["supports_effort"],
            "fallback_models": list(preset["fallback_models"]),
        }
        for provider_id, preset in PROVIDER_PRESETS.items()
    ]


def preset_models(provider_id: str) -> list[dict]:
    """预设内置模型清单 → 与 /models 相同的模型结构（无清单时为空）。"""
    preset = get_preset(provider_id)
    levels = preset["fallback_efforts"]
    return [
        {
            "id": model_id,
            "name": model_id,
            "effort_levels": list(levels) if levels else None,
            "context_window": model_context_window(model_id),
        }
        for model_id in preset["fallback_models"]
    ]


def _fernet() -> Fernet:
    secret = get_jwt_secret()
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
    return Fernet(key)


def _mask_plain(plain: str) -> str:
    """脱敏展示：明文前 4 位 + ****；空串返回空串。"""
    if not plain:
        return ""
    return plain[:4] + "****" if len(plain) > 8 else "****"


def mask_key(cipher_text: str | None) -> str:
    """脱敏展示：明文前 4 位 + ****；无法解密或未设置时为空串。"""
    return _mask_plain(decrypt_api_key(cipher_text))


def decrypt_api_key(cipher_text: str | None) -> str:
    """解密 api_key；未设置或解密失败（JWT_SECRET 轮换）返回空串。"""
    if not cipher_text:
        return ""
    try:
        return _fernet().decrypt(cipher_text.encode("ascii")).decode("utf-8")
    except InvalidToken, ValueError:
        logger.warning("模型配置的 api_key 解密失败（JWT_SECRET 可能已轮换），请重新保存配置")
        return ""


async def get_config(session: AsyncSession) -> ModelConfig | None:
    """单行配置；不存在返回 None（agent 走环境变量回退）。"""
    return await session.scalar(select(ModelConfig).order_by(ModelConfig.id).limit(1))


def normalize_provider(provider: str | None, base_url: str | None) -> tuple[str, str]:
    """解析 provider 与最终 base_url。

    - provider 为空：按 base_url 推导；
    - 预设（deepseek/glm）：base_url 强制为预设地址（忽略传入值）；
    - custom：必须提供 base_url；
    - 非法 provider：抛 400 invalid_request。
    """
    if provider in (None, ""):
        provider = derive_provider(base_url)
    if provider not in PROVIDER_PRESETS:
        raise invalid_request("provider 只能是 deepseek/glm/custom")
    if provider == "custom":
        url = (base_url or "").strip()
        if not url:
            raise invalid_request("自定义供应商必须填写 base_url")
        return "custom", url
    return provider, PROVIDER_PRESETS[provider]["base_url"]


async def save_config(
    session: AsyncSession,
    base_url: str,
    api_key: str | None,
    model: str,
    reasoning_effort: str | None,
    provider: str | None = None,
    context_window: int | None = None,
    fallback_models: Any = None,
    secondary_api_key: str | None = None,
) -> ModelConfig:
    """保存单行配置（api_key 为 None/空 = 保持旧值）。

    预设供应商强制预设 base_url；custom 必须带 base_url；不支持思考等级的
    预设会清空 reasoning_effort。换供应商但没给新 Key 时拒绝，避免旧 Key
    与新的 base_url 错配。context_window 为 None 表示未配置（清空旧值）。
    ``secondary_api_key`` 只写不读：用于无停机轮换的备用 Key；空/None 保持旧值；
    更换供应商时自动清空旧备用 Key（除非本次同时提供了新的）。
    """
    provider_id, resolved_base_url = normalize_provider(provider, base_url)
    preset = get_preset(provider_id)
    row = await get_config(session) or ModelConfig()
    old_provider = (row.provider or derive_provider(row.base_url)) if row.base_url else None
    same_endpoint = old_provider in (None, provider_id) and (
        not row.base_url or row.base_url == resolved_base_url
    )
    if row.api_key_cipher and old_provider and old_provider != provider_id and not api_key:
        raise invalid_request("更换供应商后请重新填写 API Key")
    cleaned_fallbacks = parse_fallback_models(fallback_models, model)
    if cleaned_fallbacks:
        allowed = {item["id"] for item in preset_models(provider_id)}
        if same_endpoint:
            allowed |= {item["id"] for item in await stored_model_options(session)}
        unknown = [name for name in cleaned_fallbacks if name not in allowed]
        if unknown:
            raise invalid_request(
                "fallback_models 包含当前供应商不可用的模型: " + ", ".join(unknown)
            )
    if row.base_url and row.base_url != resolved_base_url:
        # 换了供应商：之前拉取的模型列表不再可信，等管理员重新测试连接
        row.model_options = None
    provider_changed = row.base_url != resolved_base_url or (
        old_provider is not None and old_provider != provider_id
    )
    row.base_url = resolved_base_url
    row.provider = provider_id
    if api_key:  # 空值 = 保持旧密文
        row.api_key_cipher = _fernet().encrypt(api_key.encode("utf-8")).decode("ascii")
    if secondary_api_key:
        row.api_key_secondary_cipher = (
            _fernet().encrypt(secondary_api_key.encode("utf-8")).decode("ascii")
        )
    elif provider_changed:
        row.api_key_secondary_cipher = None
    row.model = model
    row.reasoning_effort = (reasoning_effort or None) if preset["supports_effort"] else None  # type: ignore[assignment]
    row.context_window = context_window
    row.fallback_models = (
        json.dumps(cleaned_fallbacks, ensure_ascii=False) if cleaned_fallbacks else None
    )
    session.add(row)
    await session.commit()
    return row


async def save_model_options(session: AsyncSession, models: list[dict]) -> None:
    """持久化供应商返回的模型列表（测试连接成功后调用）。"""
    row = await get_config(session)
    if row is None:
        row = ModelConfig(base_url="", model="")
    row.model_options = json.dumps(models, ensure_ascii=False)
    session.add(row)
    await session.commit()


async def stored_model_options(session: AsyncSession) -> list[dict]:
    """读取持久化的模型列表；无/损坏/形状不符时返回空列表。"""
    row = await get_config(session)
    if row is None or not row.model_options:
        return []
    try:
        data = json.loads(row.model_options)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [m for m in data if isinstance(m, dict) and m.get("id")]


async def resolve_effective(session: AsyncSession) -> dict:
    """合并后的生效配置（供 agent 与 /api/model-config/current）。

    无库配置或缺 api_key 时回退环境变量 DEEPSEEK_API_KEY + deepseek-chat。
    返回 dict：base_url / api_key（明文，仅供 agent 进程内使用）/ model /
    reasoning_effort（可为 None）/ source（"db" | "env"）。
    运行期默认只使用主 Key；若主 Key 缺失或解密失败（如 JWT_SECRET 轮换），
    降级尝试备用 Key，便于轮换期间不中断。
    """
    row = await get_config(session)
    if row and (row.api_key_cipher or row.api_key_secondary_cipher):
        key = decrypt_api_key(row.api_key_cipher)
        if not key:
            key = decrypt_api_key(row.api_key_secondary_cipher)
        if key:
            provider_id = row.provider or derive_provider(row.base_url)
            preset = get_preset(provider_id)
            return {
                "base_url": row.base_url,
                "api_key": key,
                "model": row.model or "deepseek-chat",
                "reasoning_effort": row.reasoning_effort or None,
                "context_window": row.context_window,
                "provider": provider_id,
                "supports_effort": preset["supports_effort"],
                "fallback_models": _stored_fallback_models(row),
                "source": "db",
            }
        # 主备均无法解密视为未设置，落到环境变量回退
    env_key = os.environ.get("DEEPSEEK_API_KEY")
    return {
        "base_url": "https://api.deepseek.com",
        "api_key": env_key or "",
        "model": "deepseek-chat",
        "reasoning_effort": None,
        "context_window": None,
        "provider": "deepseek",
        "supports_effort": True,
        "fallback_models": [],
        "source": "env",
    }


async def public_view(session: AsyncSession) -> dict:
    """管理页用的脱敏视图（不含明文 key；主/备 Key 只返回掩码与元数据）。"""
    row = await get_config(session)
    if row is None:
        return {
            "base_url": "",
            "api_key_masked": "",
            "api_key_secondary_masked": "",
            "has_secondary_key": False,
            "active_key_source": None,
            "model": "",
            "reasoning_effort": "",
            "context_window": None,
            "provider": "custom",
            "configured": False,
            "fallback_models": [],
        }
    primary = decrypt_api_key(row.api_key_cipher)
    secondary = decrypt_api_key(row.api_key_secondary_cipher)
    return {
        "base_url": row.base_url or "",
        "api_key_masked": _mask_plain(primary),
        "api_key_secondary_masked": _mask_plain(secondary),
        "has_secondary_key": bool(secondary),
        "active_key_source": ("primary" if primary else ("secondary" if secondary else None)),
        "model": row.model or "",
        "reasoning_effort": row.reasoning_effort or "",
        "context_window": row.context_window,
        # 历史配置没有 provider：按 base_url 推导，匹配不到为 custom
        "provider": row.provider or derive_provider(row.base_url),
        # JWT_SECRET 轮换导致解密失败时按"未配置"处理，避免页面误显示可用
        "configured": bool(primary or secondary),
        "fallback_models": _stored_fallback_models(row),
    }


async def rotate_api_key(
    session: AsyncSession,
    *,
    new_api_key: str | None = None,
) -> tuple[ModelConfig, str]:
    """轮换模型 Key：优先使用新 Key，否则把备用 Key 提升为主 Key。

    返回 (配置行, 方式)；方式为 ``"new_key"`` 或 ``"promote_secondary"``。
    - 提供新 Key：写入主 Key 并清空备用 Key；
    - 未提供新 Key：要求存在可解密的备用 Key，提升为主 Key 后清空备用。
    """
    row = await get_config(session)
    if row is None:
        raise invalid_request("请先保存模型配置")
    if new_api_key is not None:
        key = new_api_key.strip()
        if not key:
            raise invalid_request("new_api_key 必须是非空字符串")
        row.api_key_cipher = _fernet().encrypt(key.encode("utf-8")).decode("ascii")
        row.api_key_secondary_cipher = None
        await session.commit()
        return row, "new_key"
    if not row.api_key_secondary_cipher:
        raise invalid_request("没有可提升的备用 Key，请先配置 secondary_api_key 或提供 new_api_key")
    secondary = decrypt_api_key(row.api_key_secondary_cipher)
    if not secondary:
        raise invalid_request("备用 Key 无法解密，请重新配置 secondary_api_key")
    row.api_key_cipher = row.api_key_secondary_cipher
    row.api_key_secondary_cipher = None
    await session.commit()
    return row, "promote_secondary"
