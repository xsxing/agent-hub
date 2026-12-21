"""评测用例/结果 schema 与 JSONL 加载校验。

只使用标准库 dataclass，避免为评测脚本引入新依赖。用例字段与变更 D
（用户反馈导出）对齐：``expected`` 允许为 ``null``，``metadata`` 保留自由对象。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

CaseKind = Literal["agent", "tool", "rag"]
ResultStatus = Literal["passed", "failed", "skipped"]

CASE_KINDS = ("agent", "tool", "rag")
MESSAGE_ROLES = frozenset({"system", "user", "assistant", "tool"})

_TOP_LEVEL_FIELDS = frozenset({"id", "kind", "agent", "input", "expected", "metadata", "tools"})
_INPUT_FIELDS = frozenset({"messages", "query", "documents", "top_k", "tools"})
_EXPECTED_FIELDS = frozenset(
    {
        "contains",
        "regex",
        "equals",
        "tool_name",
        "arguments_include",
        "documents",
        "keywords",
        "min_recall",
        "min_mrr",
    }
)
DEFAULT_TOP_K = 5
MAX_TOP_K = 100


class EvalError(Exception):
    """评测运行/比较失败的通用异常。"""


class DatasetError(ValueError):
    """JSONL 数据集加载或字段校验失败。"""


@dataclass(frozen=True)
class CorpusDocument:
    """离线 RAG 语料中的一篇文档（用于默认内存检索器）。"""

    id: str
    content: str


@dataclass(frozen=True)
class EvalInput:
    """用例输入：agent/tool 用 messages（或 query 简写），rag 用 query 与可选离线语料。"""

    messages: tuple[dict[str, Any], ...] = ()
    query: str | None = None
    documents: tuple[CorpusDocument, ...] = ()
    top_k: int = DEFAULT_TOP_K


@dataclass(frozen=True)
class Expected:
    """用例期望；所有字段可选。空 Expected 表示没有确定性断言。"""

    contains: tuple[str, ...] = ()
    regex: str | None = None
    equals: str | None = None
    tool_name: str | None = None
    arguments_include: dict[str, Any] | None = None
    documents: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    min_recall: float = 1.0
    min_mrr: float = 0.0


@dataclass(frozen=True)
class EvalCase:
    """一条 JSONL 评测用例。"""

    id: str
    kind: CaseKind
    input: EvalInput
    expected: Expected | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    agent: str | None = None
    tools: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class CheckResult:
    """一条检查结果。"""

    name: str
    passed: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "detail": self.detail}


@dataclass(frozen=True)
class CaseResult:
    """一条用例的执行结果。"""

    id: str
    kind: CaseKind
    status: ResultStatus
    output: Any = ""
    checks: tuple[CheckResult, ...] = ()
    score: float | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "kind": self.kind, "status": self.status}
        if self.score is not None:
            data["score"] = self.score
        data["checks"] = [item.to_dict() for item in self.checks]
        data["output"] = self.output
        if self.error is not None:
            data["error"] = self.error
        return data


@dataclass(frozen=True)
class Report:
    """一次评测报告；``compare`` 仅在 --compare 时存在。"""

    summary: dict[str, Any]
    results: tuple[CaseResult, ...]
    compare: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "summary": self.summary,
            "results": [result.to_dict() for result in self.results],
        }
        if self.compare is not None:
            payload["compare"] = self.compare
        return payload


def build_report(
    results: Sequence[CaseResult],
    *,
    latency_ms: float | None = None,
    compare: Mapping[str, Any] | None = None,
) -> Report:
    """按 id 稳定排序并汇总结果，生成报告。

    ``pass_rate = passed / (passed + failed)``（跳过用例不计入分母；没有已执行
    用例时为 0.0），``avg_score`` 只统计有分数的结果。
    """
    ordered = tuple(sorted(results, key=lambda item: item.id))
    total = len(ordered)
    passed = sum(1 for item in ordered if item.status == "passed")
    failed = sum(1 for item in ordered if item.status == "failed")
    skipped = sum(1 for item in ordered if item.status == "skipped")
    executed = passed + failed
    summary: dict[str, Any] = {
        "total": total,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "pass_rate": passed / executed if executed else 0.0,
    }
    scores = [item.score for item in ordered if item.score is not None]
    if scores:
        summary["avg_score"] = sum(scores) / len(scores)
    if latency_ms is not None:
        summary["latency_ms"] = latency_ms
    return Report(
        summary=summary,
        results=ordered,
        compare=dict(compare) if compare is not None else None,
    )


def _non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DatasetError(f"{field_name} 必须是非空字符串")
    return value


def _optional_str(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DatasetError(f"{field_name} 必须是字符串或 null")
    return value


def _parse_str_list(
    value: Any,
    field_name: str,
    *,
    dedupe: bool = False,
) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise DatasetError(f"{field_name} 必须是字符串数组")
    items: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or item == "":
            raise DatasetError(f"{field_name}[{index}] 必须是非空字符串")
        items.append(item)
    if dedupe:
        items = list(dict.fromkeys(items))
    return tuple(items)


def _parse_probability(value: Any, field_name: str, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DatasetError(f"{field_name} 必须是 0..1 之间的数字")
    number = float(value)
    if not 0.0 <= number <= 1.0:
        raise DatasetError(f"{field_name} 必须在 0..1 之间，收到 {value!r}")
    return number


def _parse_expected(raw: Any) -> Expected | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise DatasetError("expected 必须是对象或 null")
    unknown = sorted(set(raw) - _EXPECTED_FIELDS)
    if unknown:
        raise DatasetError(f"expected 含未知字段: {', '.join(unknown)}")

    regex = _optional_str(raw.get("regex"), "expected.regex")
    if regex is not None:
        try:
            re.compile(regex)
        except re.error as exc:
            raise DatasetError(f"expected.regex 不是合法正则: {exc}") from None

    arguments_include = raw.get("arguments_include")
    if arguments_include is not None:
        if not isinstance(arguments_include, dict):
            raise DatasetError("expected.arguments_include 必须是对象")
        arguments_include = dict(arguments_include)

    tool_name = _optional_str(raw.get("tool_name"), "expected.tool_name")
    if tool_name is not None:
        tool_name = _non_empty_str(tool_name, "expected.tool_name")

    return Expected(
        contains=_parse_str_list(raw.get("contains"), "expected.contains"),
        regex=regex,
        equals=_optional_str(raw.get("equals"), "expected.equals"),
        tool_name=tool_name,
        arguments_include=arguments_include,
        documents=_parse_str_list(raw.get("documents"), "expected.documents", dedupe=True),
        keywords=_parse_str_list(raw.get("keywords"), "expected.keywords"),
        min_recall=_parse_probability(raw.get("min_recall"), "expected.min_recall", 1.0),
        min_mrr=_parse_probability(raw.get("min_mrr"), "expected.min_mrr", 0.0),
    )


def _parse_messages(value: Any, field_name: str) -> tuple[dict[str, Any], ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise DatasetError(f"{field_name} 必须是消息数组")
    messages: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise DatasetError(f"{field_name}[{index}] 必须是对象")
        role = item.get("role")
        if not isinstance(role, str) or role not in MESSAGE_ROLES:
            raise DatasetError(
                f"{field_name}[{index}].role 非法: {role!r}（允许 {sorted(MESSAGE_ROLES)}）"
            )
        content = item.get("content")
        if not isinstance(content, str):
            raise DatasetError(f"{field_name}[{index}].content 必须是字符串")
        messages.append(dict(item))
    return tuple(messages)


def _parse_documents(value: Any) -> tuple[CorpusDocument, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise DatasetError("input.documents 必须是文档数组")
    documents: list[CorpusDocument] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise DatasetError(f"input.documents[{index}] 必须是对象")
        raw_id = item.get("id")
        if raw_id is None:
            raw_id = item.get("chunk_id")
        if raw_id is None:
            raw_id = item.get("document_id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)):
            raise DatasetError(f"input.documents[{index}] 缺少有效的 id")
        doc_id = str(raw_id)
        if not doc_id:
            raise DatasetError(f"input.documents[{index}] 缺少有效的 id")
        raw_content = item.get("content")
        if raw_content is None and "text" in item:
            raw_content = item.get("text")
        if not isinstance(raw_content, str):
            raise DatasetError(f"input.documents[{index}].content 必须是字符串")
        documents.append(CorpusDocument(id=doc_id, content=raw_content))
    return tuple(documents)


def _parse_tools(value: Any, field_name: str) -> tuple[dict[str, Any], ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise DatasetError(f"{field_name} 必须是工具定义数组")
    tools: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise DatasetError(f"{field_name}[{index}] 必须是对象")
        function = item.get("function")
        if function is not None:
            if not isinstance(function, dict):
                raise DatasetError(f"{field_name}[{index}].function 必须是对象")
            name = function.get("name")
        else:
            name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise DatasetError(f"{field_name}[{index}] 缺少有效的函数名")
        tools.append(dict(item))
    return tuple(tools)


def _parse_input(raw: Any, kind: CaseKind) -> EvalInput:
    if not isinstance(raw, dict):
        raise DatasetError("input 必须是对象")
    unknown = sorted(set(raw) - _INPUT_FIELDS)
    if unknown:
        raise DatasetError(f"input 含未知字段: {', '.join(unknown)}")

    query = None
    if raw.get("query") is not None:
        query = _non_empty_str(raw.get("query"), "input.query")

    messages = _parse_messages(raw.get("messages"), "input.messages")
    documents = _parse_documents(raw.get("documents"))

    raw_top_k = raw.get("top_k")
    if raw_top_k is None:
        top_k = DEFAULT_TOP_K
    else:
        if isinstance(raw_top_k, bool) or not isinstance(raw_top_k, int):
            raise DatasetError("input.top_k 必须是正整数")
        if not 1 <= raw_top_k <= MAX_TOP_K:
            raise DatasetError(f"input.top_k 必须在 1..{MAX_TOP_K} 之间，收到 {raw_top_k}")
        top_k = raw_top_k

    if kind == "rag":
        if query is None:
            raise DatasetError("kind=rag 需要非空 input.query")
    else:
        if not messages:
            if query is None:
                raise DatasetError("kind=agent/tool 需要 input.messages 或 input.query")
            messages = ({"role": "user", "content": query},)

    return EvalInput(messages=messages, query=query, documents=documents, top_k=top_k)


def _parse_case(data: Any) -> EvalCase:
    if not isinstance(data, dict):
        raise DatasetError("每行必须是 JSON 对象")
    unknown = sorted(set(data) - _TOP_LEVEL_FIELDS)
    if unknown:
        raise DatasetError(f"未知字段: {', '.join(unknown)}")

    case_id = _non_empty_str(data.get("id"), "id")
    kind_raw = data.get("kind")
    if kind_raw not in CASE_KINDS:
        raise DatasetError(f"kind 必须是 agent/tool/rag，收到 {kind_raw!r}")
    if kind_raw == "agent":
        kind: CaseKind = "agent"
    elif kind_raw == "tool":
        kind = "tool"
    else:
        kind = "rag"

    agent: str | None = None
    if data.get("agent") is not None:
        agent = _non_empty_str(data.get("agent"), "agent")

    raw_input = data.get("input")
    eval_input = _parse_input(raw_input, kind)

    top_tools = _parse_tools(data.get("tools"), "tools")
    input_tools: tuple[dict[str, Any], ...] = ()
    if isinstance(raw_input, dict) and "tools" in raw_input:
        input_tools = _parse_tools(raw_input.get("tools"), "input.tools")
    if top_tools and input_tools:
        raise DatasetError("tools 不能同时在顶层与 input 中提供")
    tools = top_tools or input_tools
    if kind == "tool" and not tools:
        raise DatasetError("kind=tool 必须提供非空 tools")

    expected = None
    if "expected" in data:
        expected = _parse_expected(data.get("expected"))

    metadata_raw = data.get("metadata")
    if metadata_raw is None:
        metadata: dict[str, Any] = {}
    elif isinstance(metadata_raw, dict):
        metadata = dict(metadata_raw)
    else:
        raise DatasetError("metadata 必须是对象")

    return EvalCase(
        id=case_id,
        kind=kind,
        input=eval_input,
        expected=expected,
        metadata=metadata,
        agent=agent,
        tools=tools,
    )


def parse_case(data: Any) -> EvalCase:
    """校验并解析单条用例（通常来自一行 JSON）。"""
    return _parse_case(data)


def load_dataset(path: str | Path) -> list[EvalCase]:
    """读取 JSONL 数据集；每行一个 JSON 对象，空行忽略。"""
    dataset_path = Path(path)
    try:
        text = dataset_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DatasetError(f"无法读取数据集 {dataset_path}: {exc}") from None

    cases: list[EvalCase] = []
    seen_ids: dict[str, int] = {}
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DatasetError(f"第 {lineno} 行: JSON 解析失败: {exc.msg}") from None
        try:
            case = _parse_case(raw)
        except DatasetError as exc:
            raise DatasetError(f"第 {lineno} 行: {exc}") from None
        if case.id in seen_ids:
            raise DatasetError(
                f"第 {lineno} 行: 用例 id 重复: {case.id}（首次出现在第 {seen_ids[case.id]} 行）"
            )
        seen_ids[case.id] = lineno
        cases.append(case)

    if not cases:
        raise DatasetError(f"数据集为空: {dataset_path}")
    return cases
