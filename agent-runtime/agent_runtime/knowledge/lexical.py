"""知识库词法切分：索引侧全文 token、查询侧 IDF 选词与 tsquery 构造。

中文默认分词器会把整句当成一个 token，因此写入 ``search_text`` 前必须用 jieba
切分。索引侧保留正文与标题路径的全部有效词；查询侧优先用 TF-IDF 选出高信息量
的词，避免“如何/什么/我们”等常见词主导全文腿。

本模块只依赖 jieba 与标准库，不读取 ``Settings``：检索与入库两侧共用同一套
切分规则，换分词器时只需提升 :data:`TOKENIZER_VERSION` 并重新入库。
"""

from __future__ import annotations

import unicodedata

import jieba
import jieba.analyse

# 分词规则版本；写入 kb_chunks.tokenizer_version，检索时按版本过滤，避免新旧
# token 混用导致全文腿静默失效。
TOKENIZER_VERSION = "jieba-v1"

# 内置中文停用词：常见功能词、代词、疑问词与连接词。查询侧与索引侧共用，
# 保证“如何申请退款”不会因为“如何”而扩大召回面。
_STOPWORDS = frozenset(
    {
        "的",
        "了",
        "和",
        "与",
        "及",
        "或",
        "是",
        "在",
        "有",
        "无",
        "不",
        "也",
        "都",
        "就",
        "而",
        "被",
        "把",
        "着",
        "过",
        "得",
        "地",
        "我",
        "你",
        "他",
        "她",
        "它",
        "我们",
        "你们",
        "他们",
        "自己",
        "这",
        "那",
        "这个",
        "那个",
        "这些",
        "那些",
        "这里",
        "那里",
        "哪里",
        "什么",
        "怎么",
        "怎样",
        "如何",
        "为什么",
        "哪些",
        "哪个",
        "多少",
        "是否",
        "能否",
        "可以",
        "请问",
        "请",
        "吗",
        "呢",
        "吧",
        "啊",
        "呀",
        "哦",
        "以及",
        "并且",
        "但是",
        "但",
        "如果",
        "因为",
        "所以",
        "对于",
        "关于",
        "根据",
        "通过",
        "进行",
        "需要",
        "应该",
        "可能",
        "已经",
        "还是",
        "或者",
        "而且",
        "然而",
        "其中",
        "其他",
        "一些",
        "一下",
        "这样",
        "那样",
        "时候",
        "现在",
        "然后",
        "不过",
        "只是",
        "比较",
        "非常",
        "所有",
        "每个",
        "各种",
        "以上",
        "以下",
        "之间",
        "之后",
        "之前",
        "里面",
        "方面",
    }
)

# tsquery 中会改变语义的字符：布尔运算符、括号、权重与前缀通配；单引号与
# 反斜杠会破坏词元引用，也一并去掉。PostgreSQL 的 tsquery 没有可用的字符
# 转义机制，去掉这些字符才能保证 token 被当作普通词元。
_TSQUERY_SPECIAL = frozenset("&|!()<>:*'\\")


def _normalize(text: str) -> str:
    """NFKC 归一化，把全角字母/数字与兼容字符折叠成常规形式。"""
    return unicodedata.normalize("NFKC", text or "")


def _normalize_token(raw: str) -> str:
    """清洗单个 token：去首尾空白并小写化拉丁字母。"""
    return raw.strip().lower()


def _is_meaningful(token: str) -> bool:
    """token 是否可进入词法索引/查询：非停用词、非单字、且含字母或数字。"""
    if len(token) < 2:
        # 单字中文、单字母与单数字信息量过低；拉丁/数字同样要求长度 >= 2。
        return False
    if token in _STOPWORDS:
        return False
    # 纯标点、符号或空白不进入索引；CJK 字符的 isalnum() 为 True。
    return any(ch.isalnum() for ch in token)


def _append_unique(target: list[str], seen: set[str], token: str) -> bool:
    if _is_meaningful(token) and token not in seen:
        seen.add(token)
        target.append(token)
        return True
    return False


def tokenize_for_index(text: str) -> str:
    """把标题路径/正文切分为索引 token，空格连接；保持首次出现顺序。

    使用 ``cut_for_search`` 兼顾长词与子词，过滤停用词、标点、空白与单字
    token，拉丁字母统一小写并去重。返回值直接写入 ``kb_chunks.search_text``，
    由 ``to_tsvector('simple', search_text)`` 建 GIN 表达式索引。
    """
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in jieba.cut_for_search(_normalize(text)):
        _append_unique(tokens, seen, _normalize_token(raw))
    return " ".join(tokens)


def tokenize_for_query(text: str, limit: int = 32) -> list[str]:
    """查询侧选词：优先 TF-IDF 高权重词，过滤后不足时回退到 ``cut_for_search``。

    ``jieba.analyse.extract_tags`` 用通用语料 IDF 选出高信息量词；``limit`` 同时
    是 extract_tags 的 topK 与最终 token 上限。若过滤后没有任何有效词（例如纯
    标点查询），再用与索引侧相同的过滤规则回退到 ``cut_for_search``。
    """
    if limit <= 0:
        return []

    normalized = _normalize(text)
    tokens: list[str] = []
    seen: set[str] = set()
    for word, _weight in jieba.analyse.extract_tags(normalized, topK=limit, withWeight=True):
        if _append_unique(tokens, seen, _normalize_token(word)) and len(tokens) >= limit:
            break
    if tokens:
        return tokens

    for raw in jieba.cut_for_search(normalized):
        if _append_unique(tokens, seen, _normalize_token(raw)) and len(tokens) >= limit:
            break
    return tokens


def build_tsquery(tokens: list[str]) -> str:
    """把 token 列表拼成 ``to_tsquery`` 可用的查询串：``token | token``。

    逐个去掉会改变 tsquery 语义的字符（``&|!()<>:*`` 及引号/反斜杠）；清洗后
    为空的 token 跳过。没有可用 token 时返回空字符串，调用方应跳过全文腿。
    """
    cleaned = [
        "".join(ch for ch in token if ch not in _TSQUERY_SPECIAL and not ch.isspace())
        for token in tokens
    ]
    return " | ".join(token for token in cleaned if token)
