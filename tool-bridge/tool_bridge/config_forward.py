"""配置读取的转发与缓存：agent 经此读取Hub Server的全局模型配置。

维持"Agent Runtime是Tool Bridge的消费者"的架构叙事；带 5 秒内存缓存以减少每请求
一次的额外调用。缓存按 (base_url, auth_key) 隔离，进程内共享。
"""

import time

import requests

_CACHE_TTL = 5.0
_cache: dict[tuple[str, str], tuple[float, dict]] = {}


class ConfigForwardError(Exception):
    """Hub Server不可达或返回异常状态。"""


def fetch_model_config(server_url: str, token: str, timeout: float = 5.0) -> dict:
    """转发读取 {server_url 的 origins}/api/model-config/current。

    server_url 形如 http://127.0.0.1:8001（Hub Server origin）。带 5s 缓存。
    401/403 原样透传为 ConfigForwardError（由调用方转 401）；
    其他失败也抛 ConfigForwardError。
    """
    origin = server_url.rsplit("/", 1)[0] if "/mcp" in server_url else server_url.rstrip("/")
    url = f"{origin}/api/model-config/current"
    now = time.monotonic()
    key = (origin, token)
    hit = _cache.get(key)
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1]
    try:
        response = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=timeout)
    except requests.RequestException as e:
        raise ConfigForwardError(f"配置服务不可达: {type(e).__name__}") from None
    if response.status_code in (401, 403):
        raise ConfigForwardError(f"unauthorized:{response.status_code}")
    if response.status_code != 200:
        raise ConfigForwardError(f"配置服务返回异常状态（HTTP {response.status_code}）")
    try:
        data = response.json()
    except ValueError as e:
        raise ConfigForwardError("配置服务响应格式异常") from None
    if not isinstance(data, dict):
        raise ConfigForwardError("配置服务响应格式异常")
    _cache[key] = (now, data)
    return data
