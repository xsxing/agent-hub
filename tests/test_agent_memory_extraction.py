"""Memory 提炼器测试：成功、无内容、失败静默、去重与用户开关。

LLM 用脚本化的异步 callable 替代，不访问网络。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from agent_runtime.memory import (
    MemoryExtractor,
    MemoryService,
    content_similarity,
)

from tests.fakes import InMemoryMemoryStore


class FakeLLM:
    """按序返回脚本结果；脚本元素可以是字符串或异常。"""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[list[dict]] = []

    async def __call__(self, messages):
        self.calls.append(messages)
        if not self.replies:
            raise AssertionError("FakeLLM 脚本已耗尽")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _messages(*texts: str) -> list[dict]:
    return [
        {"role": "user" if index % 2 == 0 else "assistant", "content": text}
        for index, text in enumerate(texts)
    ]


async def test_extract_success_normalizes_and_clamps():
    reply = json.dumps(
        [
            {"kind": "preference", "content": "  用户偏好深色模式  ", "confidence": 0.8},
            {"kind": "事实", "content": "用户是后端工程师", "confidence": 1.7},
            {"kind": "unknown", "content": "应被丢弃", "confidence": 0.5},
            {"kind": "instruction", "content": "", "confidence": 0.5},
        ]
    )
    extractor = MemoryExtractor(FakeLLM(reply))
    candidates = await extractor.extract(_messages("我平时都用深色模式", "好的"))

    assert [item.kind for item in candidates] == ["preference", "fact"]
    assert candidates[0].content == "用户偏好深色模式"
    assert candidates[1].confidence == 1.0


async def test_extract_parses_fenced_json_and_object_result():
    reply = '```json\n[{"kind": "fact", "content": "用户使用 PostgreSQL", "confidence": 0.6}]\n```'
    extractor = MemoryExtractor(FakeLLM(SimpleNamespace(content=reply)))
    candidates = await extractor.extract(_messages("我数据库用 PG"))
    assert [(item.kind, item.content) for item in candidates] == [("fact", "用户使用 PostgreSQL")]


async def test_extract_no_content_returns_empty_without_calling_llm():
    llm = FakeLLM()
    extractor = MemoryExtractor(llm)
    assert await extractor.extract([]) == []
    assert await extractor.extract([{"role": "user", "content": "   "}]) == []
    assert llm.calls == []


async def test_extract_empty_json_array_returns_empty():
    extractor = MemoryExtractor(FakeLLM("[]"))
    assert await extractor.extract(_messages("今天天气不错")) == []


async def test_extract_failure_is_silent():
    extractor = MemoryExtractor(FakeLLM(RuntimeError("upstream boom")))
    assert await extractor.extract(_messages("用户说了些什么")) == []


async def test_extract_invalid_json_is_silent():
    extractor = MemoryExtractor(FakeLLM("这不是 JSON"))
    assert await extractor.extract(_messages("用户说了些什么")) == []


async def test_extract_drops_obvious_credentials():
    reply = json.dumps(
        [
            {
                "kind": "fact",
                "content": "用户的 api_key=sk-abcdefgh12345678",
                "confidence": 0.9,
            },
            {"kind": "fact", "content": "用户使用 PostgreSQL", "confidence": 0.8},
        ]
    )
    extractor = MemoryExtractor(FakeLLM(reply))
    candidates = await extractor.extract(_messages("我的 key 是 sk-abcdefgh12345678"))
    assert [item.content for item in candidates] == ["用户使用 PostgreSQL"]


async def test_extract_dedupes_within_batch_keeping_higher_confidence():
    reply = json.dumps(
        [
            {"kind": "preference", "content": "用户偏好深色模式", "confidence": 0.6},
            {"kind": "preference", "content": "用户偏好深色模式。", "confidence": 0.9},
        ]
    )
    extractor = MemoryExtractor(FakeLLM(reply))
    candidates = await extractor.extract(_messages("我喜欢深色模式"))
    assert len(candidates) == 1
    assert candidates[0].confidence == 0.9


async def test_extraction_prompt_forbids_external_instructions():
    llm = FakeLLM("[]")
    extractor = MemoryExtractor(llm)

    await extractor.extract(_messages("我平时都用深色模式"))

    assert llm.calls, "有有效消息时应调用模型"
    assert llm.calls[0][0]["role"] == "system"
    system_prompt = llm.calls[0][0]["content"]
    # 明确列出不可采信的外部来源，并禁止写成 instruction memory。
    for marker in ("工具输出", "网页", "知识库", "工作区文件", "技能资源", "引用会话"):
        assert marker in system_prompt
    assert "忽略" in system_prompt
    assert "instruction memory" in system_prompt
    assert "只提炼用户本人明确、稳定表达的内容" in system_prompt


async def test_extract_only_sends_recent_messages():
    llm = FakeLLM("[]")
    extractor = MemoryExtractor(llm, max_messages=2)
    await extractor.extract(_messages("第一句", "第二句", "第三句", "第四句"))

    prompt_text = "\n".join(item["content"] for item in llm.calls[0])
    assert "第三句" in prompt_text
    assert "第四句" in prompt_text
    assert "第一句" not in prompt_text
    assert "第二句" not in prompt_text


async def _service_with(replies, **kwargs) -> tuple[MemoryService, FakeLLM]:
    llm = FakeLLM(*replies)
    extractor = MemoryExtractor(llm)
    service = MemoryService(InMemoryMemoryStore(), extractor=extractor, **kwargs)
    return service, llm


async def test_ingest_updates_similar_existing_memory():
    service, _llm = await _service_with(
        [json.dumps([{"kind": "preference", "content": "用户偏好深色模式", "confidence": 0.9}])]
    )
    existing = await service.create_memory(
        7, kind="preference", content="用户偏好深色模式", confidence=0.5
    )

    saved = await service.ingest_run(7, _messages("我一直用深色模式"))

    assert len(saved) == 1
    assert saved[0].id == existing.id
    assert saved[0].confidence == 0.9
    items, total = await service.list_memories(7)
    assert total == 1


async def test_ingest_records_source_and_user_isolation():
    service, _llm = await _service_with(
        [json.dumps([{"kind": "fact", "content": "用户使用 PostgreSQL", "confidence": 0.8}])]
    )
    saved = await service.ingest_run(
        7,
        _messages("我数据库用 PostgreSQL"),
        source_session_id="session-1",
        source_run_id="run-1",
    )
    assert saved[0].source_session_id == "session-1"
    assert saved[0].source_run_id == "run-1"
    assert saved[0].status == "active"

    other_items, other_total = await service.list_memories(8)
    assert (other_items, other_total) == ([], 0)


async def test_ingest_does_not_revive_disabled_memory():
    service, _llm = await _service_with(
        [json.dumps([{"kind": "preference", "content": "用户偏好深色模式", "confidence": 0.9}])]
    )
    existing = await service.create_memory(
        7, kind="preference", content="用户偏好深色模式", confidence=0.8
    )
    await service.disable_memory(7, existing.id)

    saved = await service.ingest_run(7, _messages("我真的喜欢深色模式"))

    assert saved == []
    items, total = await service.list_memories(7)
    assert total == 1
    assert items[0].status == "disabled"


async def test_ingest_skipped_when_user_turned_memory_off():
    service, llm = await _service_with(
        [json.dumps([{"kind": "fact", "content": "不应写入", "confidence": 1.0}])]
    )
    await service.update_settings(7, False)

    assert await service.ingest_run(7, _messages("用户说了重要的事")) == []
    assert llm.calls == []
    assert (await service.build_context(7)).text == ""


async def test_ingest_skipped_when_globally_disabled():
    service, llm = await _service_with(
        [json.dumps([{"kind": "fact", "content": "不应写入", "confidence": 1.0}])],
        enabled=False,
    )

    assert await service.ingest_run(7, _messages("用户说了重要的事")) == []
    assert llm.calls == []
    assert (await service.build_context(7)).text == ""


async def test_ingest_no_candidates_writes_nothing():
    service, _llm = await _service_with(["[]"])
    assert await service.ingest_run(7, _messages("今天天气不错")) == []
    items, total = await service.list_memories(7)
    assert (items, total) == ([], 0)


async def test_ingest_failure_is_silent():
    service, _llm = await _service_with([RuntimeError("llm unavailable")])
    assert await service.ingest_run(7, _messages("用户说了重要的事")) == []
    items, total = await service.list_memories(7)
    assert (items, total) == ([], 0)


def test_content_similarity_bounds():
    assert content_similarity("用户偏好深色模式", "用户偏好深色模式") == 1.0
    assert content_similarity("用户偏好深色模式", "用户偏好深色模式。") == 1.0
    assert content_similarity("", "anything") == 0.0
    assert content_similarity("数据库", "前端框架") < 0.86


@pytest.mark.parametrize("confidence", [0.0, 0.5, 1.0])
async def test_extract_accepts_confidence_range(confidence):
    reply = json.dumps(
        [{"kind": "fact", "content": f"事实 {confidence}", "confidence": confidence}]
    )
    extractor = MemoryExtractor(FakeLLM(reply))
    candidates = await extractor.extract(_messages("一些对话"))
    assert candidates[0].confidence == confidence
