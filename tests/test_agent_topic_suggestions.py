"""AI 话题推荐：提示词构造、模型输出解析与失败降级。"""

from __future__ import annotations

import asyncio
import json

from agent_runtime.framework.config import Settings
from agent_runtime.framework.llm import LLMConfig, LLMResponse
from agent_runtime.topic_suggestions import (
    build_suggestions_prompt,
    generate_topic_suggestions,
    parse_suggestions,
)

from tests.fakes import FakeGateway

CONFIG = LLMConfig(
    provider="deepseek",
    base_url="https://api.deepseek.com",
    api_key="test-key",
    model="deepseek-chat",
)


def _json(*items: object) -> str:
    return json.dumps(list(items), ensure_ascii=False)


async def _generate(gateway, **overrides):
    settings = Settings(
        topic_suggestions_enabled=overrides.pop("enabled", True),
        topic_suggestions_timeout=overrides.pop("timeout", 2),
        topic_suggestions_max=overrides.pop("max_items", 3),
    )
    return await generate_topic_suggestions(
        gateway=gateway,
        config=CONFIG,
        user_message=overrides.pop("user_message", "什么是 RAG？"),
        assistant_reply=overrides.pop("assistant_reply", "RAG 是检索增强生成。"),
        settings=settings,
        **overrides,
    )


def test_build_prompt_includes_round_and_json_instruction():
    prompt = build_suggestions_prompt("什么是 RAG？", "RAG 是检索增强生成。")
    assert prompt[0]["role"] == "system"
    assert "JSON" in prompt[0]["content"]
    assert "什么是 RAG？" in prompt[1]["content"]
    assert "RAG 是检索增强生成。" in prompt[1]["content"]


def test_parse_plain_json_array():
    raw = _json({"label": "展开讲讲", "message": "请展开讲讲 RAG 的检索流程。"})
    assert parse_suggestions(raw, 3) == [
        {
            "action": "topic_1",
            "label": "展开讲讲",
            "message": "请展开讲讲 RAG 的检索流程。",
        }
    ]


def test_parse_code_fence_and_surrounding_text():
    raw = (
        "这是推荐：\n```json\n"
        '[{"label":"举个例子","message":"能举一个实际例子吗？"}]\n'
        "```\n希望有用。"
    )
    assert [a["label"] for a in parse_suggestions(raw, 3)] == ["举个例子"]


def test_parse_object_with_suggestions_key():
    raw = '{"suggestions": [{"label": "对比", "message": "请对比两种方案。"}]}'
    assert parse_suggestions(raw, 3)[0]["message"] == "请对比两种方案。"


def test_parse_invalid_input_returns_empty():
    assert parse_suggestions("不是 JSON", 3) == []
    assert parse_suggestions("", 3) == []
    assert parse_suggestions(None, 3) == []


def test_parse_missing_fields_are_dropped():
    raw = _json(
        {"label": "有效", "message": "有效问题"},
        {"label": "", "message": "缺 label"},
        {"label": "缺 message"},
        "字符串不是对象",
    )
    assert [a["label"] for a in parse_suggestions(raw, 3)] == ["有效"]


def test_parse_dedupes_and_caps():
    raw = _json(
        {"label": "一", "message": "同一个问题"},
        {"label": "二", "message": "同一个问题"},
        {"label": "三", "message": "第三个"},
        {"label": "四", "message": "第四个"},
    )
    actions = parse_suggestions(raw, 2)
    assert [a["message"] for a in actions] == ["同一个问题", "第三个"]
    assert [a["action"] for a in actions] == ["topic_1", "topic_2"]


async def test_generate_uses_gateway_and_parses():
    gateway = FakeGateway([('[{"label":"追问","message":"继续讲讲？"}]', [])])
    actions = await _generate(gateway)
    assert actions[0]["message"] == "继续讲讲？"
    assert gateway.seen[0]["tools"] is None
    assert gateway.seen[0]["config"].temperature == 0.4
    assert gateway.seen[0]["config"].reasoning_effort is None


async def test_generate_disabled_returns_empty_without_call():
    gateway = FakeGateway([("[]", [])])
    assert await _generate(gateway, enabled=False) == []
    assert gateway.seen == []


async def test_generate_empty_reply_returns_empty_without_call():
    gateway = FakeGateway([("[]", [])])
    assert await _generate(gateway, assistant_reply="   ") == []
    assert gateway.seen == []


async def test_generate_timeout_returns_empty():
    class SlowGateway:
        async def chat(self, messages, tools, config):
            await asyncio.sleep(5)
            return LLMResponse(content="[]")

    assert await _generate(SlowGateway(), timeout=1) == []


async def test_generate_exception_returns_empty():
    class BrokenGateway:
        async def chat(self, messages, tools, config):
            raise RuntimeError("boom")

    assert await _generate(BrokenGateway()) == []
