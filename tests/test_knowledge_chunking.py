"""知识库切块：标题层级、长度上限、硬切重叠、数量上限。"""

from dataclasses import replace

import pytest

from agent_runtime.framework.config import Settings
from agent_runtime.knowledge.chunking import ChunkingError, chunk_text

TEXT = """# 退款政策

退款条件：商品完好且七天内可申请无理由退款。

## 特殊商品

定制商品不支持无理由退款，质量问题除外。
"""


def test_headings_and_length_limit():
    settings = replace(
        Settings(), kb_chunk_chars=40, kb_chunk_overlap=5, kb_max_chunks=100
    )
    chunks = chunk_text(TEXT, settings)
    assert chunks
    assert any(chunk.heading_path == "退款政策" for chunk in chunks)
    assert any("特殊商品" in chunk.heading_path for chunk in chunks)
    assert all(len(chunk.content) <= 40 for chunk in chunks)
    assert [chunk.seq for chunk in chunks] == list(range(len(chunks)))


def test_hard_split_has_overlap():
    settings = replace(
        Settings(), kb_chunk_chars=50, kb_chunk_overlap=10, kb_max_chunks=100
    )
    chunks = chunk_text("甲" * 200, settings)
    assert len(chunks) >= 4
    assert all(len(chunk.content) <= 50 for chunk in chunks)
    assert chunks[0].content[-10:] == chunks[1].content[:10]


def test_empty_text_rejected():
    with pytest.raises(ChunkingError):
        chunk_text("   \n\n  ", Settings())


def test_chunk_count_limit():
    settings = replace(
        Settings(), kb_chunk_chars=10, kb_chunk_overlap=0, kb_max_chunks=2
    )
    with pytest.raises(ChunkingError):
        chunk_text("甲" * 100, settings)
