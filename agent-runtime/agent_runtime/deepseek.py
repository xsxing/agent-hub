"""DeepSeek 客户端封装：走 OpenAI 兼容协议，把 SDK 异常归类为 DeepseekError。"""

import json
import os

import httpx2
import openai

# DeepSeek 提供 OpenAI 兼容接口，SDK 换个 base_url 即可复用
BASE_URL = "https://api.deepseek.com"
MODEL = "deepseek-chat"
API_KEY_ENV = "DEEPSEEK_API_KEY"


class DeepseekError(Exception):
    """调用 DeepSeek 失败。

    kind:
      - "auth"     API Key 无效或未授权（401）
      - "network"  连不上 DeepSeek 服务
      - "api"      其余 API 层错误（限流、参数、服务端错误等）
    """

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class DeepseekClient:
    """包装 openai.OpenAI，chat() 返回 (content, tool_calls)。"""

    def __init__(self, api_key: str | None = None, base_url: str = BASE_URL):
        key = api_key or os.environ.get(API_KEY_ENV)
        if not key:
            raise RuntimeError(
                f"未设置环境变量 {API_KEY_ENV}，无法调用 DeepSeek"
            )
        self._client = openai.OpenAI(api_key=key, base_url=base_url)

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.3,
        model: str = MODEL,
        reasoning_effort: str | None = None,
    ) -> tuple[str, list[dict]]:
        """调一次对话补全，返回 (content, tool_calls)。

        tool_calls 元素为 {"name": str, "arguments": dict, "id": str}，
        arguments 由 SDK 返回的 JSON 字符串解析成 dict。
        content 与 tool_calls 可能同时非空，原样返回。
        model / reasoning_effort 允许按会话覆盖全局配置；effort 非空才下发
        （OpenAI 兼容 reasoning_effort 字段，供应商不支持时由 API 报错）。
        """
        kwargs: dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if reasoning_effort:
            kwargs["reasoning_effort"] = reasoning_effort
        if tools:
            kwargs["tools"] = tools
        try:
            response = self._client.chat.completions.create(**kwargs)
        except openai.AuthenticationError as e:
            raise DeepseekError("auth", f"DeepSeek 认证失败: {e}") from None
        except (openai.APIConnectionError, httpx2.HTTPError, OSError) as e:
            raise DeepseekError("network", f"连不上 DeepSeek 服务: {e}") from None
        except openai.OpenAIError as e:
            raise DeepseekError("api", f"DeepSeek API 调用失败: {e}") from None

        if not response.choices:
            # 200 但没有候选（服务端异常行为的罕见情况），按 API 层错误处理，
            # 避免 IndexError 逃过 DeepseekError → 502 的映射
            raise DeepseekError("api", "DeepSeek 返回的响应没有 choices") from None
        choice = response.choices[0]
        message = choice.message
        content = message.content or ""
        try:
            tool_calls = [
                {
                    "name": call.function.name,
                    "arguments": json.loads(call.function.arguments),
                    "id": call.id,
                }
                for call in (message.tool_calls or [])
            ]
        except (ValueError, TypeError, AttributeError) as e:
            # arguments 不是合法 JSON 等 SDK 返回不符合约定的情况，按 API 层错误处理
            raise DeepseekError("api", f"DeepSeek 返回的 tool_calls 无法解析: {e}") from None
        return content, tool_calls


# 模块级单例：create_app(deepseek=None) 时的生产默认值。
# 惰性构造缓存在这里；测试注入 fake 时永远不会触发它，
# 但这层缓存会让"先创建过 app、后删掉 Key"的用例绕过 fail fast，
# 所以测试里应通过 monkeypatch 重置 _default_client。
_default_client: DeepseekClient | None = None


def _default_deepseek() -> DeepseekClient:
    global _default_client
    if _default_client is None:
        _default_client = DeepseekClient()
    return _default_client
