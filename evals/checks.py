"""确定性断言与 RAG 指标函数。

匹配语义：
- ``contains`` / ``keywords``：所有给定字符串都出现在输出中才算通过；
- ``regex``：使用 ``re.search``；
- ``equals``：输出与期望字符串完全相等；
- ``tool_name``：精确匹配第一个 tool_call 的 name；
- ``arguments_include``：期望对象是第一个 tool_call arguments 的递归子集
  （映射逐层比较键，非映射值要求相等）；
- RAG：``recall@k`` 与 ``MRR`` 基于 ``expected.documents`` 与检索排序结果。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .schema import CheckResult, Expected

_RANK_ID_KEYS = ("chunk_id", "document_id", "id", "doc_id")


def check_contains(output: str, expected: Sequence[str]) -> CheckResult:
    missing = [needle for needle in expected if needle not in output]
    if not missing:
        return CheckResult("contains", True, "全部包含")
    return CheckResult("contains", False, f"缺少: {missing}")


def check_regex(output: str, pattern: str) -> CheckResult:
    try:
        match = re.search(pattern, output)
    except re.error as exc:
        return CheckResult("regex", False, f"非法正则: {exc}")
    if match is None:
        return CheckResult("regex", False, f"未匹配: {pattern}")
    return CheckResult("regex", True, f"匹配: {match.group(0)!r}")


def check_equals(output: str, expected: str) -> CheckResult:
    if output == expected:
        return CheckResult("equals", True, "与期望完全相等")
    return CheckResult("equals", False, f"期望 {expected!r}，实际 {output!r}")


def check_keywords(output: str, keywords: Sequence[str]) -> CheckResult:
    missing = [keyword for keyword in keywords if keyword not in output]
    if not missing:
        return CheckResult("keywords", True, "全部包含")
    return CheckResult("keywords", False, f"缺少关键词: {missing}")


def _first_tool_call(tool_calls: Sequence[Any]) -> Any | None:
    if not tool_calls:
        return None
    return tool_calls[0]


def _tool_call_field(tool_call: Any, key: str, default: Any = None) -> Any:
    if isinstance(tool_call, dict):
        return tool_call.get(key, default)
    return getattr(tool_call, key, default)


def check_tool_name(tool_calls: Sequence[Any], expected_name: str) -> CheckResult:
    call = _first_tool_call(tool_calls)
    if call is None:
        return CheckResult("tool_name", False, "模型未返回 tool_calls")
    actual = _tool_call_field(call, "name", "")
    actual_name = str(actual) if actual is not None else ""
    if actual_name == expected_name:
        return CheckResult("tool_name", True, f"工具名匹配: {expected_name}")
    return CheckResult("tool_name", False, f"期望 {expected_name}，实际 {actual_name!r}")


def _subset_mismatches(expected: Any, actual: Any, path: str) -> list[str]:
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [f"{path or 'arguments'}: 期望对象，实际 {type(actual).__name__}"]
        mismatches: list[str] = []
        for key, value in expected.items():
            child = f"{path}.{key}" if path else str(key)
            if key not in actual:
                mismatches.append(f"缺少 {child}")
            else:
                mismatches.extend(_subset_mismatches(value, actual[key], child))
        return mismatches
    if expected != actual:
        return [f"{path or 'arguments'}: 期望 {expected!r}，实际 {actual!r}"]
    return []


def check_arguments_include(tool_calls: Sequence[Any], expected: dict[str, Any]) -> CheckResult:
    call = _first_tool_call(tool_calls)
    if call is None:
        return CheckResult("arguments_include", False, "模型未返回 tool_calls")
    arguments = _tool_call_field(call, "arguments", {})
    if not isinstance(arguments, dict):
        return CheckResult(
            "arguments_include", False, f"tool_call arguments 不是对象: {arguments!r}"
        )
    mismatches = _subset_mismatches(expected, arguments, "")
    if not mismatches:
        return CheckResult("arguments_include", True, "参数包含期望子集")
    return CheckResult("arguments_include", False, "; ".join(mismatches))


def deterministic_checks(
    expected: Expected,
    *,
    output: str,
    tool_calls: Sequence[Any] = (),
) -> list[CheckResult]:
    """按 expected 中出现的字段顺序执行确定性检查。"""
    results: list[CheckResult] = []
    if expected.contains:
        results.append(check_contains(output, expected.contains))
    if expected.regex is not None:
        results.append(check_regex(output, expected.regex))
    if expected.equals is not None:
        results.append(check_equals(output, expected.equals))
    if expected.keywords:
        results.append(check_keywords(output, expected.keywords))
    if expected.tool_name is not None:
        results.append(check_tool_name(tool_calls, expected.tool_name))
    if expected.arguments_include is not None:
        results.append(check_arguments_include(tool_calls, expected.arguments_include))
    return results


# ---------------------------------------------------------------------------
# RAG 指标
# ---------------------------------------------------------------------------


def ranked_item_ids(item: Any) -> tuple[str, ...]:
    """从检索结果项提取可用于匹配 expected.documents 的 id 列表。

    支持纯字符串，或包含 ``chunk_id`` / ``document_id`` / ``id`` / ``doc_id``
    的对象；同一项命中任意一个 id 即认为该位置与相关文档匹配。
    """
    if isinstance(item, str):
        return (item,) if item else ()
    if isinstance(item, dict):
        ids: list[str] = []
        for key in _RANK_ID_KEYS:
            value = item.get(key)
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                continue
            text = str(value)
            if text:
                ids.append(text)
        return tuple(dict.fromkeys(ids))
    if isinstance(item, int) and not isinstance(item, bool):
        return (str(item),)
    return ()


def primary_ranked_id(item: Any) -> str:
    """取检索结果项的主 id 用于报告输出。"""
    ids = ranked_item_ids(item)
    return ids[0] if ids else ""


def _relevant_set(relevant: Sequence[str]) -> set[str]:
    return {str(item) for item in relevant if str(item)}


def recall_at_k(relevant: Sequence[str], ranked: Sequence[Any], k: int) -> float:
    """``recall@k = |relevant ∩ top_k| / |relevant|``；relevant 为空返回 0.0。"""
    relevant_ids = _relevant_set(relevant)
    if not relevant_ids or k <= 0:
        return 0.0
    top_ids: set[str] = set()
    for item in ranked[:k]:
        top_ids.update(ranked_item_ids(item))
    hits = len(relevant_ids & top_ids)
    return hits / len(relevant_ids)


def first_relevant_rank(relevant: Sequence[str], ranked: Sequence[Any]) -> int | None:
    """第一个命中相关文档的排序位置（从 1 开始）；无命中返回 None。"""
    relevant_ids = _relevant_set(relevant)
    if not relevant_ids:
        return None
    for rank, item in enumerate(ranked, start=1):
        if relevant_ids & set(ranked_item_ids(item)):
            return rank
    return None


def mrr(relevant: Sequence[str], ranked: Sequence[Any]) -> float:
    """``MRR = 1 / rank(first relevant)``；无命中为 0。"""
    rank = first_relevant_rank(relevant, ranked)
    if rank is None:
        return 0.0
    return 1.0 / rank


@dataclass(frozen=True)
class RagMetrics:
    """一次 RAG 用例的检索指标。"""

    recall_at_k: float
    mrr: float
    hits: int
    relevant_count: int
    first_relevant_rank: int | None
    top_k: int


def compute_rag_metrics(
    relevant: Sequence[str],
    ranked: Sequence[Any],
    k: int,
) -> RagMetrics:
    """计算 top-k 窗口内的 recall@k、MRR 与命中数。"""
    relevant_ids = _relevant_set(relevant)
    window = list(ranked[: max(k, 0)])
    recall = recall_at_k(relevant, window, k)
    metrics_mrr = mrr(relevant, window)
    rank = first_relevant_rank(relevant, window)
    top_ids: set[str] = set()
    for item in window:
        top_ids.update(ranked_item_ids(item))
    hits = len(relevant_ids & top_ids)
    return RagMetrics(
        recall_at_k=recall,
        mrr=metrics_mrr,
        hits=hits,
        relevant_count=len(relevant_ids),
        first_relevant_rank=rank,
        top_k=k,
    )


def rag_metric_checks(
    metrics: RagMetrics,
    *,
    min_recall: float = 1.0,
    min_mrr: float = 0.0,
) -> list[CheckResult]:
    """把 RAG 指标转换为带阈值判定与可读说明的检查结果。"""
    recall_passed = metrics.recall_at_k + 1e-9 >= min_recall
    recall_detail = (
        f"recall@k={metrics.recall_at_k:.4f} "
        f"({metrics.hits}/{metrics.relevant_count}), hits={metrics.hits}, k={metrics.top_k}"
    )
    rank_text = "none" if metrics.first_relevant_rank is None else str(metrics.first_relevant_rank)
    mrr_passed = metrics.mrr + 1e-9 >= min_mrr
    mrr_detail = f"mrr={metrics.mrr:.4f}, first_relevant_rank={rank_text}"
    return [
        CheckResult("recall@k", recall_passed, recall_detail),
        CheckResult("mrr", mrr_passed, mrr_detail),
    ]
