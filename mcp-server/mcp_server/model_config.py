"""全局模型配置：单行存储 + Fernet 加密的 API key + 读取/脱敏。

密钥从 JWT_SECRET 派生（SHA-256 → urlsafe base64）；JWT_SECRET 轮换后
旧密文解不开，按"未设置"处理并记日志（用户需重新保存配置）。
"""

import base64
import hashlib
import json
import logging

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app
from sqlalchemy import select

from .extensions import db
from .models import ModelConfig

logger = logging.getLogger(__name__)

# reasoning_effort 的合法值；空串/None 表示用模型默认
VALID_EFFORTS = ("low", "high", "max")


class ConfigError(Exception):
    """模型配置的业务错误（400 + 中文原因）。"""


def _fernet() -> Fernet:
    secret = current_app.config["JWT_SECRET"]
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
    return Fernet(key)


def mask_key(cipher_text: str | None) -> str:
    """脱敏展示：明文前 4 位 + ****；无法解密或未设置时为空串。"""
    plain = decrypt_api_key(cipher_text)
    if not plain:
        return ""
    return plain[:4] + "****" if len(plain) > 8 else "****"


def decrypt_api_key(cipher_text: str | None) -> str:
    """解密 api_key；未设置或解密失败（JWT_SECRET 轮换）返回空串。"""
    if not cipher_text:
        return ""
    try:
        return _fernet().decrypt(cipher_text.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        logger.warning("模型配置的 api_key 解密失败（JWT_SECRET 可能已轮换），请重新保存配置")
        return ""


def get_config() -> ModelConfig | None:
    """单行配置；不存在返回 None（agent 走环境变量回退）。"""
    return db.session.scalar(select(ModelConfig).order_by(ModelConfig.id).limit(1))


def save_config(base_url: str, api_key: str | None, model: str, reasoning_effort: str | None) -> ModelConfig:
    """保存单行配置（api_key 为 None/空 = 保持旧值）。

    返回保存后的行。base_url / model 必填由调用方（端点）校验。
    """
    row = get_config() or ModelConfig()
    if row.base_url and row.base_url != base_url:
        # 换了供应商：之前拉取的模型列表不再可信，等管理员重新测试连接
        row.model_options = None
    row.base_url = base_url
    if api_key:  # 空值 = 保持旧密文
        row.api_key_cipher = _fernet().encrypt(api_key.encode("utf-8")).decode("ascii")
    row.model = model
    row.reasoning_effort = reasoning_effort or None
    db.session.add(row)
    db.session.commit()
    return row


def save_model_options(models: list[dict]) -> None:
    """持久化供应商返回的模型列表（测试连接成功后调用）。"""
    row = get_config()
    if row is None:
        row = ModelConfig(base_url="", model="")
    row.model_options = json.dumps(models, ensure_ascii=False)
    db.session.add(row)
    db.session.commit()


def stored_model_options() -> list[dict]:
    """读取持久化的模型列表；无/损坏/形状不符时返回空列表。"""
    row = get_config()
    if row is None or not row.model_options:
        return []
    try:
        data = json.loads(row.model_options)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [m for m in data if isinstance(m, dict) and m.get("id")]


def resolve_effective() -> dict:
    """合并后的生效配置（供 agent 与 /api/model-config/current）。

    无库配置或缺 api_key 时回退环境变量 DEEPSEEK_API_KEY + deepseek-chat。
    返回 dict：base_url / api_key（明文，仅供 agent 进程内使用）/ model /
    reasoning_effort（可为 None）/ source（"db" | "env"）。
    """
    import os

    row = get_config()
    if row and row.api_key_cipher:
        key = decrypt_api_key(row.api_key_cipher)
        if key:
            return {
                "base_url": row.base_url,
                "api_key": key,
                "model": row.model or "deepseek-chat",
                "reasoning_effort": row.reasoning_effort or None,
                "source": "db",
            }
        # 解密失败视为未设置，落到环境变量回退
    env_key = os.environ.get("DEEPSEEK_API_KEY")
    return {
        "base_url": "https://api.deepseek.com",
        "api_key": env_key or "",
        "model": "deepseek-chat",
        "reasoning_effort": None,
        "source": "env",
    }


def public_view() -> dict:
    """管理页用的脱敏视图（不含明文 key）。"""
    row = get_config()
    if row is None:
        return {"base_url": "", "api_key_masked": "", "model": "", "reasoning_effort": "", "configured": False}
    plain = decrypt_api_key(row.api_key_cipher)
    masked = (plain[:4] + "****" if len(plain) > 8 else "****") if plain else ""
    return {
        "base_url": row.base_url or "",
        "api_key_masked": masked,
        "model": row.model or "",
        "reasoning_effort": row.reasoning_effort or "",
        # JWT_SECRET 轮换导致解密失败时按"未配置"处理，避免页面误显示可用
        "configured": bool(plain),
    }
