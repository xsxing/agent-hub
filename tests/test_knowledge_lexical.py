"""词法切分：中文/英文/混排、停用词、查询选词上限与 tsquery 构造。"""

from agent_runtime.knowledge.lexical import (
    TOKENIZER_VERSION,
    build_tsquery,
    tokenize_for_index,
    tokenize_for_query,
)


def test_tokenizer_version():
    assert TOKENIZER_VERSION == "jieba-v1"


def test_index_chinese_tokens():
    tokens = tokenize_for_index("退款政策与申请流程").split()
    assert {"退款", "政策", "申请", "流程"} <= set(tokens)
    # 停用词“与”不进入索引
    assert "与" not in tokens


def test_index_english_lowercases_and_dedupes():
    assert tokenize_for_index("Refund Policy Refund") == "refund policy"


def test_index_mixed_language():
    tokens = tokenize_for_index("退款 Refund Policy 申请").split()
    assert {"退款", "refund", "policy", "申请"} <= set(tokens)
    # 全部 token 为小写拉丁或中文
    assert tokens == [token.lower() for token in tokens]


def test_index_drops_stopwords():
    tokens = tokenize_for_index("如何申请退款").split()
    assert "如何" not in tokens
    assert {"申请", "退款"} <= set(tokens)


def test_index_drops_single_characters():
    tokens = tokenize_for_index("AI 与 大模型 a 1").split()
    # 单字母 a、单数字 1 与单字“与”都被丢弃
    assert "a" not in tokens
    assert "1" not in tokens
    assert "与" not in tokens


def test_index_heading_text_is_tokenized():
    # 调用方传入 f"{heading_path}\n{content}" 时，标题与正文都应进入 token
    tokens = tokenize_for_index("退款政策\n申请流程").split()
    assert {"退款", "政策", "申请", "流程"} <= set(tokens)


def test_index_punctuation_and_empty_input():
    assert tokenize_for_index("") == ""
    assert tokenize_for_index("   \n\t") == ""
    assert tokenize_for_index("!!! ??? ......") == ""


def test_query_uses_idf_and_drops_stopwords():
    tokens = tokenize_for_query("如何申请退款")
    assert "如何" not in tokens
    assert "退款" in tokens


def test_query_respects_limit():
    text = "退款 政策 申请 流程 审批 到账 发票 报销 客服 工单"
    tokens = tokenize_for_query(text, limit=3)
    assert len(tokens) <= 3
    assert len(tokens) == len(set(tokens))


def test_query_falls_back_for_plain_text():
    # extract_tags 对纯停用词可能返回空；回退到 cut_for_search 后仍需过滤
    tokens = tokenize_for_query("如何 什么", limit=8)
    assert tokens == []


def test_query_punctuation_and_empty_input():
    assert tokenize_for_query("") == []
    assert tokenize_for_query("   ") == []
    assert tokenize_for_query("!!! ??? ......") == []


def test_build_tsquery_empty():
    assert build_tsquery([]) == ""
    assert build_tsquery(["", "   "]) == ""


def test_build_tsquery_joins_with_or():
    assert build_tsquery(["退款", "政策"]) == "退款 | 政策"


def test_build_tsquery_escapes_operators():
    # &|!()<>:* 不得改变布尔语义；清洗后保留普通字符
    assert build_tsquery(["a&b", "c|d", "e!f"]) == "ab | cd | ef"
    assert build_tsquery(["x(y)<z>:*"]) == "xyz"
    assert build_tsquery(["keep", "&|"]) == "keep"
