"""agent 侧配置转发的轻量封装：带缓存的 GET（经Tool Bridge）。"""

import time

import requests

_CACHE_TTL = 5.0
_cache: dict[tuple[str, str], tuple[float, dict]] = {}


class ConfigFetchError(Exception):
    """配置读取失败。kind 语义同 DeepseekError（api/network）。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def fetch_backend_config(tool_bridge_url: str, token: str, timeout: float = 5.0) -> dict:
    """读取Tool Bridge转发的 /api/model-config/current（5 秒内存缓存）。

    tool_bridge_url 形如 http://127.0.0.1:8002（Tool Bridge origin）。
    401 → kind "auth"；不可达/其他状态 → kind "network"。
    """
    origin = tool_bridge_url.rstrip("/")
    if "/api" in origin:
        origin = origin.split("/api")[0]
    url = f"{origin}/api/model-config/current"
    now = time.monotonic()
    key = (origin, token)
    hit = _cache.get(key)
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1]
    try:
        response = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=timeout)
    except requests.RequestException as e:
        raise ConfigFetchError("network", f"配置服务不可达: {type(e).__name__}") from None
    if response.status_code == 401:
        raise ConfigFetchError("auth", "令牌无效，请重新登录")
    if response.status_code != 200:
        raise ConfigFetchError("network", f"配置服务返回异常状态（HTTP {response.status_code}）")
    try:
        data = response.json()
    except ValueError as e:
        raise ConfigFetchError("network", "配置服务响应格式异常") from None
    if not isinstance(data, dict):
        raise ConfigFetchError("network", "配置服务响应格式异常")
    _cache[key] = (now, data)
    return data
