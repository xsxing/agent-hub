"""评测执行器：可注入 gateway / retriever / judge gateway，不依赖网络或数据库。

- agent/tool 用例只读调用 ``agent_runtime.agents.get_agent`` 取系统提示词，
  通过 ``LLMGateway.chat`` 调模型；不写库、不触发审批；
- RAG 用例通过可注入 retriever 获取排序结果；未注入时使用只依赖用例
  ``input.documents`` 的离线词项重叠检索器，保证示例可无网络运行；
- LLM-as-judge 默认关闭，失败/非法 JSON 标记失败，绝不静默通过。
"""

from __future__ import annotations

import inspect
import json
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from agent_runtime.agents import get_agent
from agent_runtime.framework.llm import LLMConfig, LLMGateway, LLMResponse

from .checks import (
    compute_rag_metrics,
    deterministic_checks,
    primary_ranked_id,
    rag_metric_checks,
)
from .schema import (
    CaseResult,
    CheckResult,
    CorpusDocument,
    EvalCase,
    EvalError,
    Expected,
    Report,
    build_report,
)

DEFAULT_AGENT = "chat"
DEFAULT_JUDGE_THRESHOLD = 0.5

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]")


class Retriever(Protocol):
    """RAG 检索器协议；同步/异步实现均可。"""

    async def retrieve(
        self,
        query: str,
        *,
        top_k: int,
        case: EvalCase,
    ) -> list[Any]: ...


def build_env_llm_config(*, require_key: bool = False) -> LLMConfig:
    """从环境变量构造 CLI 默认 ``LLMConfig``（复用 agent_runtime 的 litellm 网关）。

    变量：``EVAL_API_KEY`` / ``DEEPSEEK_API_KEY``、``EVAL_PROVIDER``（默认
    deepseek）、``EVAL_BASE_URL``、``EVAL_MODEL``（回退 ``DEEPSEEK_MODEL`` /
    deepseek-chat）。
    """
    api_key = os.environ.get("EVAL_API_KEY") or os.environ.get("DEEPSEEK_API_KEY", "")
    if require_key and not api_key:
        raise EvalError(
            "未配置模型 API Key：请设置 DEEPSEEK_API_KEY（或 EVAL_API_KEY），"
            "或使用 --dry-run / --filter rag 运行不依赖模型的用例"
        )
    return LLMConfig(
        provider=os.environ.get("EVAL_PROVIDER") or "deepseek",
        base_url=os.environ.get("EVAL_BASE_URL") or "https://api.deepseek.com",
        api_key=api_key,
        model=(os.environ.get("EVAL_MODEL") or os.environ.get("DEEPSEEK_MODEL") or "deepseek-chat"),
    )


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


class OfflineLexicalRetriever:
    """离线基线检索器：对用例 ``input.documents`` 做词项重叠排序，不联网。"""

    async def retrieve(
        self,
        query: str,
        *,
        top_k: int,
        case: EvalCase,
    ) -> list[dict[str, Any]]:
        if not case.input.documents:
            raise EvalError(
                "未配置 retriever，且用例缺少 input.documents 语料；请注入 retriever 或提供离线语料"
            )
        query_tokens = set(_tokenize(query))
        scored: list[tuple[int, int, CorpusDocument]] = []
        for index, document in enumerate(case.input.documents):
            document_tokens = set(_tokenize(document.content))
            score = len(query_tokens & document_tokens)
            scored.append((score, index, document))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [
            {
                "chunk_id": document.id,
                "document_id": document.id,
                "content": document.content,
                "score": float(score),
            }
            for score, _index, document in scored[:top_k]
        ]


def _invoke_retriever(function: Callable[..., Any], query: str, top_k: int, case: EvalCase) -> Any:
    """按签名适配常见 retriever 调用形态，避免吞掉函数内部 TypeError。"""
    try:
        signature = inspect.signature(function)
    except TypeError, ValueError:
        return function(query, top_k=top_k, case=case)
    shapes: list[tuple[tuple[Any, ...], dict[str, Any]]] = [
        ((query,), {"top_k": top_k, "case": case}),
        ((query,), {"top_k": top_k}),
        ((query,), {"k": top_k, "case": case}),
        ((query,), {"k": top_k}),
        ((query, top_k, case), {}),
        ((query, top_k), {}),
        ((query,), {}),
    ]
    for args, kwargs in shapes:
        try:
            signature.bind(*args, **kwargs)
        except TypeError:
            continue
        return function(*args, **kwargs)
    return function(query, top_k=top_k, case=case)


async def _call_retriever(retriever: Any, query: str, *, top_k: int, case: EvalCase) -> list[Any]:
    function = getattr(retriever, "retrieve", None)
    if not callable(function):
        function = getattr(retriever, "search", None)
    if not callable(function):
        if callable(retriever):
            function = retriever
        else:
            raise EvalError(
                "retriever 必须提供 retrieve/search(query, top_k=..., case=...) 方法或为可调用对象"
            )
    result = _invoke_retriever(function, query, top_k, case)
    if inspect.isawaitable(result):
        result = await result
    if isinstance(result, (str, bytes)) or not isinstance(result, (list, tuple)):
        raise EvalError("retriever 必须返回检索结果列表")
    return list(result)


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if lines:
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def parse_judge_response(text: str) -> tuple[float, str]:
    """解析 judge 返回的 ``{score, reason}`` JSON；非法响应抛 ValueError。"""
    if not isinstance(text, str):
        raise ValueError("judge 响应必须是字符串")
    stripped = text.strip()
    candidates: list[str] = []
    for candidate in (stripped, _strip_code_fence(stripped)):
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        snippet = stripped[start : end + 1]
        if snippet not in candidates:
            candidates.append(snippet)

    payload: Any = None
    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError, TypeError:
            continue
        if isinstance(payload, dict):
            break
        payload = None
    if not isinstance(payload, dict):
        raise ValueError(f"judge 返回内容不是合法 JSON 对象: {text[:200]!r}")

    score = payload.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        raise ValueError(f"judge JSON 缺少合法 score（0..1 数字）: {score!r}")
    score_value = float(score)
    if not 0.0 <= score_value <= 1.0:
        raise ValueError(f"judge score 超出 0..1: {score!r}")
    reason = payload.get("reason", "")
    if reason is None:
        reason = ""
    if not isinstance(reason, str):
        raise ValueError(f"judge JSON 的 reason 必须是字符串: {reason!r}")
    return score_value, reason


def _build_judge_messages(case: EvalCase, output: str) -> list[dict[str, Any]]:
    lines: list[str] = [
        "请根据对话输入、用户反馈/元数据与期望评估下面的候选回答。",
        "评分规则：1 表示完全满足，0 表示完全未满足；分数必须在 0 到 1 之间。",
        '只输出一个 JSON 对象，不要输出 Markdown 或其它文字，格式：{"score": 0.0, "reason": "简短原因"}',
        "",
    ]
    if case.input.messages:
        lines.append("对话输入：")
        for message in case.input.messages:
            lines.append(f"[{message.get('role')}] {message.get('content')}")
        lines.append("")
    if case.metadata:
        lines.append("元数据（可能包含用户反馈 comment、历史被反馈回答 bad_answer 等）：")
        lines.append(json.dumps(case.metadata, ensure_ascii=False, sort_keys=True))
        lines.append("")
    if case.expected is not None:
        expected_payload = {
            "contains": list(case.expected.contains),
            "regex": case.expected.regex,
            "equals": case.expected.equals,
            "keywords": list(case.expected.keywords),
        }
        lines.append("期望字段：")
        lines.append(json.dumps(expected_payload, ensure_ascii=False, sort_keys=True))
        lines.append("")
    lines.extend(["候选回答：", output])
    return [
        {"role": "system", "content": "你是严格、客观的评测裁判，只返回 JSON。"},
        {"role": "user", "content": "\n".join(lines)},
    ]


def _error_text(exc: BaseException) -> str:
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


@dataclass(frozen=True)
class _JudgeOutcome:
    score: float | None
    check: CheckResult
    error: str | None


class EvalRunner:
    """评测执行器；所有外部依赖均可注入，便于离线单测。"""

    def __init__(
        self,
        *,
        gateway: LLMGateway | None = None,
        config: LLMConfig | None = None,
        retriever: Any | None = None,
        judge_gateway: LLMGateway | None = None,
        judge_config: LLMConfig | None = None,
        judge: bool = False,
        judge_threshold: float = DEFAULT_JUDGE_THRESHOLD,
        agent_override: str | None = None,
        dry_run: bool = False,
    ) -> None:
        if isinstance(judge_threshold, bool) or not 0.0 <= float(judge_threshold) <= 1.0:
            raise ValueError("judge_threshold 必须在 0..1 之间")
        self.gateway = gateway
        self.config = config
        self.retriever = retriever
        self.judge_gateway = judge_gateway if judge_gateway is not None else gateway
        self.judge_config = judge_config if judge_config is not None else config
        self.judge = judge
        self.judge_threshold = float(judge_threshold)
        self.agent_override = agent_override
        self.dry_run = dry_run

    def _config_for_llm(self) -> LLMConfig:
        return self.config or build_env_llm_config()

    def _config_for_judge(self) -> LLMConfig:
        return self.judge_config or self.config or build_env_llm_config()

    async def run(self, cases: Sequence[EvalCase]) -> Report:
        started = time.perf_counter()
        results = [await self.run_case(case) for case in cases]
        latency_ms = (time.perf_counter() - started) * 1000.0
        return build_report(results, latency_ms=latency_ms)

    async def run_case(self, case: EvalCase) -> CaseResult:
        try:
            if case.kind == "rag":
                return await self._run_rag(case)
            return await self._run_llm_case(case)
        except Exception as exc:  # 单用例异常不阻断整批评测
            return CaseResult(
                id=case.id,
                kind=case.kind,
                status="failed",
                output="",
                error=_error_text(exc),
            )

    async def _run_llm_case(self, case: EvalCase) -> CaseResult:
        if self.dry_run:
            return CaseResult(id=case.id, kind=case.kind, status="skipped", output="")
        if self.gateway is None:
            return CaseResult(
                id=case.id,
                kind=case.kind,
                status="failed",
                output="",
                error="未配置 LLM gateway",
            )

        agent_name = self.agent_override or case.agent or DEFAULT_AGENT
        agent_spec = get_agent(agent_name)
        if agent_spec is None:
            return CaseResult(
                id=case.id,
                kind=case.kind,
                status="failed",
                output="",
                error=f"agent 不存在或未启用: {agent_name}",
            )

        messages: list[dict[str, Any]] = [{"role": "system", "content": agent_spec.system_prompt}]
        messages.extend(dict(message) for message in case.input.messages)
        tools = [dict(tool) for tool in case.tools] if case.kind == "tool" else None
        response = await self.gateway.chat(messages, tools, self._config_for_llm())
        output = response.content or ""
        tool_calls = list(response.tool_calls or [])

        expected = case.expected or Expected()
        check_results = deterministic_checks(expected, output=output, tool_calls=tool_calls)
        score: float | None = None
        judge_error: str | None = None
        if self.judge and case.kind == "agent":
            outcome = await self._judge(case, output)
            score = outcome.score
            check_results.append(outcome.check)
            judge_error = outcome.error
        if not check_results:
            return CaseResult(id=case.id, kind=case.kind, status="skipped", output=output)

        failed = judge_error is not None or any(not check.passed for check in check_results)
        return CaseResult(
            id=case.id,
            kind=case.kind,
            status="failed" if failed else "passed",
            output=output,
            checks=tuple(check_results),
            score=score,
            error=judge_error,
        )

    async def _judge(self, case: EvalCase, output: str) -> _JudgeOutcome:
        if self.judge_gateway is None:
            detail = "未配置 judge gateway，无法评分"
            return _JudgeOutcome(None, CheckResult("judge", False, detail), detail)
        messages = _build_judge_messages(case, output)
        try:
            response: LLMResponse = await self.judge_gateway.chat(
                messages, None, self._config_for_judge()
            )
        except Exception as exc:
            detail = f"judge 调用失败: {exc}"
            return _JudgeOutcome(None, CheckResult("judge", False, detail), _error_text(exc))
        try:
            score, reason = parse_judge_response(response.content or "")
        except ValueError as exc:
            detail = f"judge 响应解析失败: {exc}"
            return _JudgeOutcome(None, CheckResult("judge", False, detail), detail)
        passed = score + 1e-9 >= self.judge_threshold
        detail = f"score={score:.4f}, threshold={self.judge_threshold:.2f}, reason={reason}"
        return _JudgeOutcome(score, CheckResult("judge", passed, detail), None)

    async def _run_rag(self, case: EvalCase) -> CaseResult:
        expected = case.expected or Expected()
        if not expected.documents:
            return CaseResult(
                id=case.id,
                kind="rag",
                status="skipped",
                output=[],
                error="expected.documents 为空，跳过 RAG 指标",
            )
        query = case.input.query or ""
        top_k = case.input.top_k
        retriever = self.retriever if self.retriever is not None else OfflineLexicalRetriever()
        ranked_all = await _call_retriever(retriever, query, top_k=top_k, case=case)
        ranked = ranked_all[:top_k]
        metrics = compute_rag_metrics(expected.documents, ranked, top_k)
        check_results = rag_metric_checks(
            metrics,
            min_recall=expected.min_recall,
            min_mrr=expected.min_mrr,
        )
        output = [primary_ranked_id(item) for item in ranked]
        if (
            expected.contains
            or expected.regex is not None
            or expected.equals is not None
            or expected.keywords
        ):
            parts: list[str] = []
            for item in ranked:
                content: Any = None
                if isinstance(item, dict):
                    content = item.get("content")
                    if content is None:
                        content = item.get("text")
                if isinstance(content, str):
                    parts.append(content)
                else:
                    parts.append(primary_ranked_id(item))
            check_results.extend(
                deterministic_checks(expected, output="\n".join(parts), tool_calls=())
            )
        passed = all(item.passed for item in check_results)
        return CaseResult(
            id=case.id,
            kind="rag",
            status="passed" if passed else "failed",
            output=output,
            checks=tuple(check_results),
            score=metrics.recall_at_k,
        )


async def run_cases(
    cases: Sequence[EvalCase],
    *,
    gateway: LLMGateway | None = None,
    config: LLMConfig | None = None,
    retriever: Any | None = None,
    judge_gateway: LLMGateway | None = None,
    judge_config: LLMConfig | None = None,
    judge: bool = False,
    judge_threshold: float = DEFAULT_JUDGE_THRESHOLD,
    agent: str | None = None,
    dry_run: bool = False,
) -> Report:
    """便捷函数：用给定依赖构造 ``EvalRunner`` 并运行全部用例。"""
    runner = EvalRunner(
        gateway=gateway,
        config=config,
        retriever=retriever,
        judge_gateway=judge_gateway,
        judge_config=judge_config,
        judge=judge,
        judge_threshold=judge_threshold,
        agent_override=agent,
        dry_run=dry_run,
    )
    return await runner.run(cases)


# ---------------------------------------------------------------------------
# 基线比较
# ---------------------------------------------------------------------------


def _report_payload(report: Report | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(report, Report):
        return report.to_dict()
    if isinstance(report, Mapping):
        return report
    raise EvalError("报告必须是 Report 或 JSON 对象")


@dataclass(frozen=True)
class _ReportSummaryValues:
    pass_rate: float
    avg_score: float | None


def _validated_report(
    payload: Mapping[str, Any],
    label: str,
) -> tuple[_ReportSummaryValues, dict[str, dict[str, Any]]]:
    if not isinstance(payload, Mapping):
        raise EvalError(f"{label}不是 JSON 对象")
    summary = payload.get("summary")
    if not isinstance(summary, Mapping):
        raise EvalError(f"{label}缺少 summary 对象")
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        raise EvalError(f"{label}缺少 results 数组")

    results: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(raw_results):
        if not isinstance(item, Mapping):
            raise EvalError(f"{label} results[{index}] 必须是对象")
        case_id = item.get("id")
        status = item.get("status")
        if not isinstance(case_id, str) or not case_id:
            raise EvalError(f"{label} results[{index}] 缺少 id")
        if status not in ("passed", "failed", "skipped"):
            raise EvalError(f"{label} results[{index}].status 非法: {status!r}")
        results[case_id] = dict(item)

    pass_rate_raw = summary.get("pass_rate")
    if pass_rate_raw is None:
        passed = sum(1 for item in results.values() if item["status"] == "passed")
        failed = sum(1 for item in results.values() if item["status"] == "failed")
        pass_rate = passed / (passed + failed) if (passed + failed) else 0.0
    elif isinstance(pass_rate_raw, bool) or not isinstance(pass_rate_raw, (int, float)):
        raise EvalError(f"{label}的 summary.pass_rate 必须是数字")
    else:
        pass_rate = float(pass_rate_raw)

    avg_score_raw = summary.get("avg_score")
    avg_score: float | None
    if avg_score_raw is None:
        avg_score = None
    elif isinstance(avg_score_raw, bool) or not isinstance(avg_score_raw, (int, float)):
        raise EvalError(f"{label}的 summary.avg_score 必须是数字")
    else:
        avg_score = float(avg_score_raw)
    return _ReportSummaryValues(pass_rate=pass_rate, avg_score=avg_score), results


def compare_reports(
    current: Report | Mapping[str, Any],
    baseline: Report | Mapping[str, Any],
) -> dict[str, Any]:
    """比较当前报告与基线报告，输出汇总差异、新失败/修复列表与是否退化。"""
    current_summary, current_results = _validated_report(_report_payload(current), "当前报告")
    baseline_summary, baseline_results = _validated_report(_report_payload(baseline), "基线报告")

    new_failures: list[str] = []
    fixed: list[str] = []
    status_changes: list[dict[str, str]] = []
    for case_id in sorted(current_results):
        current_status = str(current_results[case_id]["status"])
        baseline_item = baseline_results.get(case_id)
        baseline_status = str(baseline_item["status"]) if baseline_item is not None else None
        if current_status == "failed" and baseline_status != "failed":
            new_failures.append(case_id)
        if baseline_status == "failed" and current_status == "passed":
            fixed.append(case_id)
        if baseline_status is not None and baseline_status != current_status:
            status_changes.append(
                {"id": case_id, "baseline": baseline_status, "current": current_status}
            )

    baseline_pass_rate = baseline_summary.pass_rate
    current_pass_rate = current_summary.pass_rate
    pass_rate_delta = current_pass_rate - baseline_pass_rate
    baseline_avg = baseline_summary.avg_score
    current_avg = current_summary.avg_score
    avg_score_delta = (
        current_avg - baseline_avg if current_avg is not None and baseline_avg is not None else None
    )
    regressed = bool(new_failures) or pass_rate_delta < -1e-9
    return {
        "baseline_pass_rate": baseline_pass_rate,
        "current_pass_rate": current_pass_rate,
        "pass_rate_delta": pass_rate_delta,
        "baseline_avg_score": baseline_avg,
        "current_avg_score": current_avg,
        "avg_score_delta": avg_score_delta,
        "new_failures": new_failures,
        "fixed": fixed,
        "status_changes": status_changes,
        "regressed": regressed,
    }
