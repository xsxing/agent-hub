"""生效模型配置的解析：全局配置（经Tool Bridge转发）+ 会话覆盖的合并。

- 无全局配置（或Hub Server未保存）时回退环境变量 DEEPSEEK_API_KEY + deepseek-chat，
  与历史行为一致。
- 每次请求解析一次（Tool Bridge侧有 5 秒缓存），配置变更即时生效，无需重启。
- 会话覆盖只允许 model / reasoning_effort 两个字段。
"""

import os
from dataclasses import dataclass

from .deepseek import MODEL, DeepseekClient

# reasoning_effort 合法值；None/空 = 用模型默认
VALID_EFFORTS = ("low", "high", "max")


class ModelConfigError(Exception):
    """配置读取失败（Tool Bridge/Hub Server不可达、令牌失效等）。kind 语义同 DeepseekError。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass
class EffectiveConfig:
    base_url: str
    api_key: str
    model: str
    reasoning_effort: str | None
    fallback_models: tuple[str, ...] = ()


def _clean_override(value, allowed: tuple = ()) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if allowed and value not in allowed:
        return None
    return value


def merge(backend: dict, session_override: dict | None) -> EffectiveConfig:
    """全局配置（Hub Server /api/model-config/current 的响应）+ 会话覆盖 → 生效配置。

    库配置没有 Key 时，回退 agent 自己的 DEEPSEEK_API_KEY（部署时该变量只注入
    agent 进程，Hub Server读不到）；两者都没有才报未配置。
    """
    base = backend.get("api_key") or os.environ.get("DEEPSEEK_API_KEY")
    if not base:
        raise ModelConfigError(
            "api", "模型服务未配置：请在管理页保存模型配置，或设置环境变量 DEEPSEEK_API_KEY"
        )
    override = session_override if isinstance(session_override, dict) else {}
    effort = _clean_override(override.get("reasoning_effort"), VALID_EFFORTS) or _clean_override(
        backend.get("reasoning_effort"), VALID_EFFORTS
    )
    if backend.get("supports_effort") is False:
        # 供应商（如 GLM）不支持 reasoning_effort：全局与会话覆盖都清空
        effort = None
    primary = _clean_override(override.get("model")) or backend.get("model") or MODEL
    raw_fallbacks = backend.get("fallback_models")
    fallbacks: list[str] = []
    if isinstance(raw_fallbacks, list):
        for item in raw_fallbacks:
            if not isinstance(item, str) or not item.strip():
                continue
            name = item.strip()
            if name == primary or name in fallbacks:
                continue
            fallbacks.append(name)
            if len(fallbacks) >= 3:
                break
    return EffectiveConfig(
        base_url=backend.get("base_url") or "https://api.deepseek.com",
        api_key=base,
        model=primary,
        reasoning_effort=effort,
        fallback_models=tuple(fallbacks),
    )


def build_client(config: EffectiveConfig) -> DeepseekClient:
    """按生效配置构造 DeepSeek 客户端（内部构造 openai.AsyncOpenAI，无网络调用）。

    必须返回 DeepseekClient 而不是裸 openai.AsyncOpenAI：生产路径直接
    ``await client.chat(...)``，而裸客户端的 ``.chat`` 是资源对象、不可调用。
    """
    return DeepseekClient(api_key=config.api_key, base_url=config.base_url)
