"""评测回归工具（evals）单元测试：用例校验、确定性检查、RAG 指标、runner、judge、报告与 CLI。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from agent_runtime.framework.llm import LLMConfig, LLMResponse
from agent_runtime.framework.presets.chat import SYSTEM_PROMPT as CHAT_SYSTEM_PROMPT
from agent_runtime.framework.presets.planning import PLANNER_PROMPT

from evals import checks, runner, schema
from evals.run import main
from evals.runner import EvalRunner, compare_reports, parse_judge_response, run_cases
from evals.schema import (
    CaseResult,
    DatasetError,
    EvalCase,
    EvalError,
    Expected,
    build_report,
    load_dataset,
    parse_case,
)
from tests.fakes import FakeGateway

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_order",
            "description": "按订单号查询订单",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer"},
                    "options": {"type": "object"},
                },
                "required": ["order_id"],
            },
        },
    }
]


def llm_config() -> LLMConfig:
    return LLMConfig(
        provider="eval",
        base_url="http://eval.invalid",
        api_key="",
        model="eval-model",
        temperature=0.1,
    )


def write_jsonl(path: Path, rows: list[dict[str, Any] | str]) -> Path:
    lines = [row if isinstance(row, str) else json.dumps(row, ensure_ascii=False) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def agent_case_data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "agent-1",
        "kind": "agent",
        "input": {"messages": [{"role": "user", "content": "你好"}]},
        "expected": {"contains": ["你好"]},
    }
    data.update(overrides)
    return data


def rag_case_data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "rag-1",
        "kind": "rag",
        "input": {
            "query": "退款政策 七天",
            "top_k": 1,
            "documents": [
                {"id": "doc-shipping", "content": "发货时间通常为三天。"},
                {"id": "doc-refund", "content": "商品完好且七天内可申请无理由退款。"},
            ],
        },
        "expected": {"documents": ["doc-refund"], "min_recall": 1.0, "min_mrr": 1.0},
    }
    data.update(overrides)
    return data


class FakeRetriever:
    def __init__(self, results: list[Any]):
        self.results = results
        self.seen: list[dict[str, Any]] = []

    async def retrieve(self, query: str, *, top_k: int, case: EvalCase) -> list[Any]:
        self.seen.append({"query": query, "top_k": top_k, "case": case.id})
        return list(self.results[:top_k])


class RaisingRetriever:
    async def retrieve(self, query: str, *, top_k: int, case: EvalCase) -> list[Any]:
        raise RuntimeError("retriever boom")


# ---------------------------------------------------------------------------
# 加载与校验
# ---------------------------------------------------------------------------


def test_load_dataset_valid_agent_tool_rag_and_defaults(tmp_path):
    tool_row = {
        "id": "tool-1",
        "kind": "tool",
        "agent": "chat",
        "input": {"messages": [{"role": "user", "content": "查订单 123"}]},
        "tools": TOOLS,
        "expected": {"tool_name": "get_order", "arguments_include": {"order_id": 123}},
        "metadata": {"source": "unit"},
    }
    feedback_row = {
        "id": "fb-1",
        "kind": "agent",
        "agent": "chat",
        "input": {"messages": [{"role": "user", "content": "问题"}]},
        "expected": None,
        "metadata": {"source": "feedback", "comment": "答案不对", "bad_answer": "旧回答"},
    }
    rag_row = rag_case_data()
    dataset = write_jsonl(
        tmp_path / "ds.jsonl", [agent_case_data(), tool_row, feedback_row, rag_row]
    )

    cases = load_dataset(dataset)
    assert [case.id for case in cases] == ["agent-1", "tool-1", "fb-1", "rag-1"]
    assert cases[0].kind == "agent"
    assert cases[0].agent is None
    assert cases[0].input.top_k == 5
    assert cases[1].tools == tuple(TOOLS)
    assert cases[2].expected is None
    assert cases[2].metadata["comment"] == "答案不对"
    assert cases[3].input.query == "退款政策 七天"
    assert [doc.id for doc in cases[3].input.documents] == ["doc-shipping", "doc-refund"]


def test_load_dataset_skips_blank_lines(tmp_path):
    dataset = write_jsonl(
        tmp_path / "ds.jsonl",
        [json.dumps(agent_case_data()), "", "   ", json.dumps(agent_case_data(id="agent-2"))],
    )
    cases = load_dataset(dataset)
    assert [case.id for case in cases] == ["agent-1", "agent-2"]


def test_load_dataset_reports_line_number_for_invalid_json(tmp_path):
    dataset = write_jsonl(tmp_path / "ds.jsonl", [agent_case_data(), "{not json"])
    with pytest.raises(DatasetError, match="第 2 行"):
        load_dataset(dataset)


def test_load_dataset_rejects_empty_and_duplicate_ids(tmp_path):
    empty = write_jsonl(tmp_path / "empty.jsonl", [])
    with pytest.raises(DatasetError, match="为空"):
        load_dataset(empty)

    dup = write_jsonl(tmp_path / "dup.jsonl", [agent_case_data(), agent_case_data()])
    with pytest.raises(DatasetError, match="重复"):
        load_dataset(dup)


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"kind": "agent", "input": {"query": "hi"}}, "id"),
        ({"id": "", "kind": "agent", "input": {"query": "hi"}}, "id"),
        ({"id": "x", "kind": "chat", "input": {"query": "hi"}}, "kind"),
        ({"id": "x", "kind": "agent", "input": {}}, "messages"),
        (
            {"id": "x", "kind": "agent", "input": {"messages": [{"role": "user"}]}},
            "content",
        ),
        (
            {"id": "x", "kind": "agent", "input": {"messages": [{"role": "nope", "content": "a"}]}},
            "role",
        ),
        ({"id": "x", "kind": "rag", "input": {"query": ""}}, "query"),
        ({"id": "x", "kind": "tool", "input": {"query": "hi"}, "tools": []}, "tools"),
        (
            {"id": "x", "kind": "tool", "input": {"query": "hi"}, "tools": [{"bad": 1}]},
            "tools",
        ),
        (
            {"id": "x", "kind": "rag", "input": {"query": "q", "documents": [{"id": "d"}]}},
            "content",
        ),
    ],
)
def test_parse_case_validation_errors(payload, message):
    with pytest.raises(DatasetError, match=message):
        parse_case(payload)


def test_parse_case_rejects_unknown_fields_and_bad_regex():
    with pytest.raises(DatasetError, match="未知字段"):
        parse_case(agent_case_data(unexpected=1))
    with pytest.raises(DatasetError, match="未知字段"):
        parse_case(agent_case_data(expected={"contains": ["a"], "typo": 1}))
    with pytest.raises(DatasetError, match="正则"):
        parse_case(agent_case_data(expected={"regex": "("}))
    with pytest.raises(DatasetError, match="min_recall"):
        parse_case(agent_case_data(expected={"documents": ["d"], "min_recall": 2}))


def test_parse_case_query_shorthand_and_top_k_validation():
    case = parse_case({"id": "q", "kind": "agent", "input": {"query": "hello"}})
    assert case.input.messages == ({"role": "user", "content": "hello"},)
    with pytest.raises(DatasetError, match="top_k"):
        parse_case(rag_case_data(input={"query": "q", "top_k": 0}))
    with pytest.raises(DatasetError, match="top_k"):
        parse_case(rag_case_data(input={"query": "q", "top_k": True}))


# ---------------------------------------------------------------------------
# 确定性检查
# ---------------------------------------------------------------------------


def test_check_contains_pass_and_fail():
    assert checks.check_contains("法国首都是巴黎", ["巴黎", "首都"]).passed is True
    failed = checks.check_contains("法国首都是巴黎", ["巴黎", "伦敦"])
    assert failed.passed is False
    assert "伦敦" in failed.detail


def test_check_regex_pass_and_fail():
    assert checks.check_regex("答案是 42", r"\b42\b").passed is True
    failed = checks.check_regex("答案是 41", r"\b42\b")
    assert failed.passed is False
    assert "未匹配" in failed.detail


def test_check_equals_and_keywords():
    assert checks.check_equals("hello", "hello").passed is True
    failed = checks.check_equals("hello ", "hello")
    assert failed.passed is False
    assert "期望" in failed.detail
    assert checks.check_keywords("退款政策说明", ["退款", "政策"]).passed is True
    assert checks.check_keywords("退款说明", ["退款", "政策"]).passed is False


def test_check_tool_name_and_arguments_include():
    calls = [
        {
            "name": "get_order",
            "arguments": {
                "order_id": 123,
                "options": {"verbose": True, "dry_run": False},
                "tags": ["a", "b"],
            },
            "id": "c1",
        }
    ]
    assert checks.check_tool_name(calls, "get_order").passed is True
    wrong = checks.check_tool_name(calls, "cancel_order")
    assert wrong.passed is False
    assert "cancel_order" in wrong.detail
    missing = checks.check_tool_name([], "get_order")
    assert missing.passed is False
    assert "tool_calls" in missing.detail

    ok = checks.check_arguments_include(calls, {"order_id": 123, "options": {"verbose": True}})
    assert ok.passed is True
    bad_value = checks.check_arguments_include(calls, {"options": {"verbose": False}})
    assert bad_value.passed is False
    assert "options.verbose" in bad_value.detail
    missing_key = checks.check_arguments_include(calls, {"order_id": 123, "nope": 1})
    assert missing_key.passed is False
    assert "nope" in missing_key.detail
    no_calls = checks.check_arguments_include([], {"order_id": 1})
    assert no_calls.passed is False


def test_deterministic_checks_runs_all_present_fields():
    expected = Expected(
        contains=("巴黎",),
        regex=r"首都",
        equals="法国首都是巴黎",
        keywords=("巴黎",),
        tool_name="get_order",
        arguments_include={"order_id": 123},
    )
    result = checks.deterministic_checks(
        expected,
        output="法国首都是巴黎",
        tool_calls=[{"name": "get_order", "arguments": {"order_id": 123}}],
    )
    assert [item.name for item in result] == [
        "contains",
        "regex",
        "equals",
        "keywords",
        "tool_name",
        "arguments_include",
    ]
    assert all(item.passed for item in result)

    failed = checks.deterministic_checks(expected, output="法国首都是伦敦", tool_calls=[])
    assert any(not item.passed for item in failed)
    assert [item.name for item in failed if not item.passed] == [
        "contains",
        "equals",
        "keywords",
        "tool_name",
        "arguments_include",
    ]


# ---------------------------------------------------------------------------
# RAG 指标
# ---------------------------------------------------------------------------


def test_recall_at_k_and_mrr_values():
    relevant = ["d1", "d2"]
    ranked = ["d3", "d2", "d1"]
    assert checks.recall_at_k(relevant, ranked, k=1) == pytest.approx(0.0)
    assert checks.recall_at_k(relevant, ranked, k=2) == pytest.approx(0.5)
    assert checks.recall_at_k(relevant, ranked, k=3) == pytest.approx(1.0)
    assert checks.mrr(relevant, ranked) == pytest.approx(0.5)
    metrics = checks.compute_rag_metrics(relevant, ranked, k=2)
    assert metrics.hits == 1
    assert metrics.relevant_count == 2
    assert metrics.first_relevant_rank == 2
    assert metrics.recall_at_k == pytest.approx(0.5)
    assert metrics.mrr == pytest.approx(0.5)


def test_rag_metrics_match_document_and_chunk_ids():
    ranked = [
        {"document_id": "d2", "chunk_id": "c2"},
        {"document_id": "d1", "chunk_id": "c1"},
    ]
    by_doc = checks.compute_rag_metrics(["d1"], ranked, k=2)
    assert by_doc.mrr == pytest.approx(0.5)
    assert by_doc.recall_at_k == pytest.approx(1.0)
    by_chunk = checks.compute_rag_metrics(["c1"], ranked, k=2)
    assert by_chunk.mrr == pytest.approx(0.5)
    assert by_chunk.recall_at_k == pytest.approx(1.0)
    assert checks.ranked_item_ids(ranked[0]) == ("c2", "d2")


def test_rag_metrics_no_hits_and_empty_relevant():
    assert checks.recall_at_k(["d1"], ["d2", "d3"], k=2) == 0.0
    assert checks.mrr(["d1"], ["d2", "d3"]) == 0.0
    assert checks.recall_at_k([], ["d1"], k=2) == 0.0
    assert checks.mrr([], ["d1"]) == 0.0
    metrics = checks.compute_rag_metrics(["d1"], ["d2"], k=1)
    assert metrics.hits == 0
    assert metrics.first_relevant_rank is None


def test_rag_metric_checks_thresholds():
    metrics = checks.compute_rag_metrics(["d1", "d2"], ["d2", "d3"], k=2)
    assert metrics.recall_at_k == pytest.approx(0.5)
    assert metrics.mrr == pytest.approx(1.0)
    default_checks = checks.rag_metric_checks(metrics)
    assert [item.name for item in default_checks] == ["recall@k", "mrr"]
    assert default_checks[0].passed is False
    assert default_checks[1].passed is True
    relaxed = checks.rag_metric_checks(metrics, min_recall=0.5, min_mrr=0.9)
    assert all(item.passed for item in relaxed)
    assert "recall@k=0.5000" in relaxed[0].detail
    assert "hits=1" in relaxed[0].detail
    assert "mrr=1.0000" in relaxed[1].detail
    strict_mrr = checks.rag_metric_checks(metrics, min_recall=0.5, min_mrr=1.1)
    assert strict_mrr[1].passed is False


# ---------------------------------------------------------------------------
# Runner：agent / tool / rag
# ---------------------------------------------------------------------------


async def test_runner_agent_case_uses_chat_system_prompt_and_no_tools():
    case = parse_case(agent_case_data())
    gateway = FakeGateway([LLMResponse(content="你好，很高兴见到你")])
    config = llm_config()
    report = await EvalRunner(gateway=gateway, config=config).run([case])

    assert len(gateway.seen) == 1
    seen = gateway.seen[0]
    assert seen["messages"][0] == {"role": "system", "content": CHAT_SYSTEM_PROMPT}
    assert seen["messages"][1] == {"role": "user", "content": "你好"}
    assert seen["tools"] is None
    assert seen["config"] is config
    result = report.results[0]
    assert result.status == "passed"
    assert result.output == "你好，很高兴见到你"
    assert result.checks[0].name == "contains"
    assert report.summary["passed"] == 1
    assert report.summary["pass_rate"] == 1.0


async def test_runner_agent_case_explicit_agent_and_unknown_agent():
    case = parse_case(
        agent_case_data(
            agent="planner",
            input={"messages": [{"role": "user", "content": "做个计划"}]},
            expected={"contains": ["计划"]},
        )
    )
    gateway = FakeGateway([LLMResponse(content="计划如下")])
    report = await EvalRunner(gateway=gateway, config=llm_config()).run([case])
    assert gateway.seen[0]["messages"][0]["content"] == PLANNER_PROMPT
    assert report.results[0].status == "passed"

    unknown = parse_case(agent_case_data(id="agent-unknown", agent="does-not-exist"))
    report = await EvalRunner(gateway=FakeGateway(), config=llm_config()).run([unknown])
    result = report.results[0]
    assert result.status == "failed"
    assert "agent" in (result.error or "")


async def test_runner_agent_case_without_expected_is_skipped_without_judge():
    case = parse_case(agent_case_data(id="fb-1", expected=None))
    gateway = FakeGateway([LLMResponse(content="回答")])
    report = await EvalRunner(gateway=gateway, config=llm_config()).run([case])
    result = report.results[0]
    assert result.status == "skipped"
    assert result.checks == ()
    assert report.summary["skipped"] == 1
    assert report.summary["pass_rate"] == 0.0
    assert "avg_score" not in report.summary


async def test_runner_tool_case_passes_tools_and_checks_tool_call():
    case = parse_case(
        {
            "id": "tool-1",
            "kind": "tool",
            "input": {"messages": [{"role": "user", "content": "查订单 123"}]},
            "tools": TOOLS,
            "expected": {
                "tool_name": "get_order",
                "arguments_include": {"order_id": 123, "options": {"verbose": True}},
            },
        }
    )
    response = LLMResponse(
        content="",
        tool_calls=[
            {
                "name": "get_order",
                "arguments": {"order_id": 123, "options": {"verbose": True, "dry_run": False}},
                "id": "call-1",
            }
        ],
    )
    gateway = FakeGateway([response])
    report = await EvalRunner(gateway=gateway, config=llm_config()).run([case])

    assert gateway.seen[0]["tools"] == TOOLS
    result = report.results[0]
    assert result.status == "passed"
    assert [item.name for item in result.checks] == ["tool_name", "arguments_include"]
    assert all(item.passed for item in result.checks)


async def test_runner_tool_case_wrong_tool_fails():
    case = parse_case(
        {
            "id": "tool-1",
            "kind": "tool",
            "input": {"query": "查订单 123"},
            "tools": TOOLS,
            "expected": {"tool_name": "get_order", "arguments_include": {"order_id": 123}},
        }
    )
    gateway = FakeGateway(
        [LLMResponse(content="", tool_calls=[{"name": "cancel_order", "arguments": {}}])]
    )
    report = await EvalRunner(gateway=gateway, config=llm_config()).run([case])
    result = report.results[0]
    assert result.status == "failed"
    assert report.summary["failed"] == 1


async def test_runner_agent_gateway_error_marks_case_failed():
    class BrokenGateway:
        async def chat(self, messages, tools, config):
            raise RuntimeError("网络中断")

        async def stream_chat(self, messages, tools, config):  # pragma: no cover
            yield LLMResponse(content="")

    case = parse_case(agent_case_data())
    report = await EvalRunner(gateway=BrokenGateway(), config=llm_config()).run([case])
    result = report.results[0]
    assert result.status == "failed"
    assert "网络中断" in (result.error or "")
    assert report.results[0].error is not None


async def test_runner_dry_run_skips_llm_cases_but_runs_rag(tmp_path):
    rag = parse_case(rag_case_data())
    agent = parse_case(agent_case_data())
    report = await EvalRunner(dry_run=True).run([agent, rag])
    by_id = {result.id: result for result in report.results}
    assert by_id["agent-1"].status == "skipped"
    assert by_id["rag-1"].status == "passed"


async def test_runner_rag_offline_corpus_default_retriever():
    case = parse_case(rag_case_data())
    report = await EvalRunner().run([case])
    result = report.results[0]
    assert result.status == "passed"
    assert result.score == pytest.approx(1.0)
    assert result.output == ["doc-refund"]
    assert [item.name for item in result.checks] == ["recall@k", "mrr"]
    assert "recall@k=1.0000" in result.checks[0].detail
    assert "mrr=1.0000" in result.checks[1].detail


async def test_runner_rag_injected_retriever_metrics_and_empty_expected():
    case = parse_case(
        {
            "id": "rag-2",
            "kind": "rag",
            "input": {"query": "q", "top_k": 3},
            "expected": {
                "documents": ["doc-a", "doc-b"],
                "min_recall": 1.0,
                "min_mrr": 0.0,
            },
        }
    )
    retriever = FakeRetriever(
        [
            {"document_id": "doc-c"},
            {"document_id": "doc-b"},
            {"chunk_id": "doc-a"},
        ]
    )
    report = await EvalRunner(retriever=retriever).run([case])
    result = report.results[0]
    assert retriever.seen == [{"query": "q", "top_k": 3, "case": "rag-2"}]
    assert result.status == "passed"
    assert result.score == pytest.approx(1.0)
    assert result.output == ["doc-c", "doc-b", "doc-a"]
    assert "mrr=0.5000" in result.checks[1].detail
    assert "first_relevant_rank=2" in result.checks[1].detail

    no_docs = parse_case(
        {
            "id": "rag-empty",
            "kind": "rag",
            "input": {"query": "q"},
            "expected": {"documents": []},
        }
    )
    skipped = await EvalRunner(retriever=retriever).run([no_docs])
    assert skipped.results[0].status == "skipped"
    assert "documents" in (skipped.results[0].error or "")


async def test_runner_rag_missing_retriever_and_retriever_error_fail():
    no_corpus = parse_case(
        {
            "id": "rag-nocorpus",
            "kind": "rag",
            "input": {"query": "q"},
            "expected": {"documents": ["d"]},
        }
    )
    report = await EvalRunner().run([no_corpus])
    assert report.results[0].status == "failed"
    assert "input.documents" in (report.results[0].error or "")

    case = parse_case(rag_case_data(id="rag-boom"))
    report = await EvalRunner(retriever=RaisingRetriever()).run([case])
    assert report.results[0].status == "failed"
    assert "retriever boom" in (report.results[0].error or "")


async def test_runner_supports_plain_callable_retriever():
    case = parse_case(rag_case_data(id="rag-callable"))

    async def retrieve(query: str, top_k: int) -> list[str]:
        return ["doc-refund"][:top_k]

    report = await EvalRunner(retriever=retrieve).run([case])
    assert report.results[0].status == "passed"


# ---------------------------------------------------------------------------
# LLM-as-judge
# ---------------------------------------------------------------------------


def test_parse_judge_response_robust_and_strict():
    assert parse_judge_response('{"score": 0.5, "reason": "ok"}') == (0.5, "ok")
    assert parse_judge_response('```json\n{"score": 0.75, "reason": "good"}\n```') == (
        0.75,
        "good",
    )
    assert parse_judge_response('说明：{"score": 1, "reason": "x"} 结束') == (1.0, "x")
    assert parse_judge_response('{"score": 0.4}') == (0.4, "")
    for bad in (
        "not json",
        '{"reason": "missing"}',
        '{"score": 1.5, "reason": "too high"}',
        '{"score": true, "reason": "bool"}',
        '{"score": "0.5", "reason": "string"}',
        '{"score": 0.5, "reason": 1}',
    ):
        with pytest.raises(ValueError):
            parse_judge_response(bad)


async def test_runner_judge_scores_agent_case_and_sends_context():
    case = parse_case(
        agent_case_data(
            id="fb-1",
            expected=None,
            metadata={
                "source": "feedback",
                "rating": "down",
                "comment": "答案引用了错误文档",
                "bad_answer": "错误的旧回答",
            },
        )
    )
    gateway = FakeGateway([LLMResponse(content="这是候选回答")])
    judge_gateway = FakeGateway([LLMResponse(content='{"score": 0.9, "reason": "回答了问题"}')])
    config = llm_config()
    report = await EvalRunner(
        gateway=gateway,
        config=config,
        judge_gateway=judge_gateway,
        judge=True,
    ).run([case])

    result = report.results[0]
    assert result.status == "passed"
    assert result.score == pytest.approx(0.9)
    assert result.checks[0].name == "judge"
    assert result.checks[0].passed is True
    assert "0.9" in result.checks[0].detail
    joined = "\n".join(str(m.get("content", "")) for m in judge_gateway.seen[0]["messages"])
    assert "这是候选回答" in joined
    assert "答案引用了错误文档" in joined
    assert "错误的旧回答" in joined
    assert judge_gateway.seen[0]["tools"] is None
    assert report.summary["avg_score"] == pytest.approx(0.9)


async def test_runner_judge_below_threshold_fails():
    case = parse_case(agent_case_data(id="a", expected=None))
    gateway = FakeGateway([LLMResponse(content="回答")])
    judge_gateway = FakeGateway([LLMResponse(content='{"score": 0.2, "reason": "不完整"}')])
    report = await EvalRunner(
        gateway=gateway,
        config=llm_config(),
        judge_gateway=judge_gateway,
        judge=True,
        judge_threshold=0.5,
    ).run([case])
    result = report.results[0]
    assert result.status == "failed"
    assert result.score == pytest.approx(0.2)
    assert result.checks[0].passed is False


async def test_runner_judge_runs_alongside_deterministic_checks():
    case = parse_case(agent_case_data(id="a", expected={"contains": ["回答"]}))
    gateway = FakeGateway([LLMResponse(content="回答内容")])
    judge_gateway = FakeGateway([LLMResponse(content='{"score": 0.1, "reason": "差"}')])
    report = await EvalRunner(
        gateway=gateway,
        config=llm_config(),
        judge_gateway=judge_gateway,
        judge=True,
    ).run([case])
    result = report.results[0]
    assert result.status == "failed"
    assert [item.name for item in result.checks] == ["contains", "judge"]
    assert result.checks[0].passed is True
    assert result.checks[1].passed is False


@pytest.mark.parametrize(
    "judge_text",
    [
        "not json at all",
        '{"score": 1.2, "reason": "越界"}',
        '{"reason": "没有分数"}',
    ],
)
async def test_runner_judge_malformed_response_never_passes(judge_text):
    case = parse_case(agent_case_data(id="a", expected={"contains": ["回答"]}))
    gateway = FakeGateway([LLMResponse(content="回答")])
    judge_gateway = FakeGateway([LLMResponse(content=judge_text)])
    report = await EvalRunner(
        gateway=gateway,
        config=llm_config(),
        judge_gateway=judge_gateway,
        judge=True,
    ).run([case])
    result = report.results[0]
    assert result.status == "failed"
    assert result.score is None
    assert result.error
    judge_check = next(item for item in result.checks if item.name == "judge")
    assert judge_check.passed is False


async def test_runner_judge_fenced_json_and_gateway_exception():
    case = parse_case(agent_case_data(id="a", expected=None))
    report = await EvalRunner(
        gateway=FakeGateway([LLMResponse(content="回答")]),
        config=llm_config(),
        judge_gateway=FakeGateway(
            [LLMResponse(content='```json\n{"score": 0.8, "reason": "ok"}\n```')]
        ),
        judge=True,
    ).run([case])
    assert report.results[0].status == "passed"
    assert report.results[0].score == pytest.approx(0.8)

    class BrokenJudge:
        async def chat(self, messages, tools, config):
            raise RuntimeError("judge down")

        async def stream_chat(self, messages, tools, config):  # pragma: no cover
            yield LLMResponse(content="")

    report = await EvalRunner(
        gateway=FakeGateway([LLMResponse(content="回答")]),
        config=llm_config(),
        judge_gateway=BrokenJudge(),
        judge=True,
    ).run([case])
    result = report.results[0]
    assert result.status == "failed"
    assert result.score is None
    assert "judge down" in (result.error or "")


# ---------------------------------------------------------------------------
# 报告与 compare
# ---------------------------------------------------------------------------


def test_build_report_summary_pass_rate_avg_score_and_sorting():
    results = [
        CaseResult(id="b", kind="agent", status="passed", score=0.8),
        CaseResult(id="a", kind="agent", status="failed", score=0.2, error="失败"),
        CaseResult(id="c", kind="agent", status="skipped"),
    ]
    report = build_report(results, latency_ms=12.5)
    summary = report.summary
    assert summary["total"] == 3
    assert summary["passed"] == 1
    assert summary["failed"] == 1
    assert summary["skipped"] == 1
    assert summary["pass_rate"] == pytest.approx(0.5)
    assert summary["avg_score"] == pytest.approx(0.5)
    assert summary["latency_ms"] == pytest.approx(12.5)
    assert [item.id for item in report.results] == ["a", "b", "c"]
    payload = report.to_dict()
    assert payload["summary"]["total"] == 3
    assert payload["results"][0] == {
        "id": "a",
        "kind": "agent",
        "status": "failed",
        "score": 0.2,
        "checks": [],
        "output": "",
        "error": "失败",
    }

    skipped_only = build_report([CaseResult(id="x", kind="agent", status="skipped")])
    assert skipped_only.summary["pass_rate"] == 0.0
    assert "avg_score" not in skipped_only.summary
    assert "latency_ms" not in skipped_only.summary


def _report_dict(
    entries: list[tuple[str, str, float | None]],
    *,
    pass_rate: float | None = None,
    avg_score: float | None = None,
) -> dict[str, Any]:
    results = [
        {"id": cid, "kind": "agent", "status": status, "checks": [], "output": ""}
        | ({"score": score} if score is not None else {})
        for cid, status, score in entries
    ]
    passed = sum(1 for _, status, _ in entries if status == "passed")
    failed = sum(1 for _, status, _ in entries if status == "failed")
    skipped = sum(1 for _, status, _ in entries if status == "skipped")
    executed = passed + failed
    if pass_rate is None:
        pass_rate = passed / executed if executed else 0.0
    summary: dict[str, Any] = {
        "total": len(entries),
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "pass_rate": pass_rate,
    }
    if avg_score is not None:
        summary["avg_score"] = avg_score
    return {"summary": summary, "results": results}


def test_compare_reports_new_failure_and_fixed_cases():
    baseline = _report_dict(
        [
            ("a", "passed", None),
            ("b", "passed", None),
            ("c", "failed", None),
            ("d", "skipped", None),
        ]
    )
    current = _report_dict(
        [
            ("a", "passed", None),
            ("b", "failed", None),
            ("c", "passed", None),
            ("d", "skipped", None),
        ]
    )
    diff = compare_reports(current, baseline)
    assert diff["new_failures"] == ["b"]
    assert diff["fixed"] == ["c"]
    assert diff["pass_rate_delta"] == pytest.approx(0.0)
    assert diff["regressed"] is True
    assert any(
        change["id"] == "b" and change["current"] == "failed" for change in diff["status_changes"]
    )


def test_compare_reports_pass_rate_regression_without_new_failure():
    baseline = _report_dict([("a", "failed", None)], pass_rate=0.8)
    current = _report_dict([("a", "failed", None)], pass_rate=0.5)
    diff = compare_reports(current, baseline)
    assert diff["new_failures"] == []
    assert diff["pass_rate_delta"] == pytest.approx(-0.3)
    assert diff["regressed"] is True


def test_compare_reports_identical_and_fixed_not_regressed():
    baseline = _report_dict([("a", "failed", None)], pass_rate=0.0)
    current = _report_dict([("a", "passed", None)], pass_rate=1.0)
    diff = compare_reports(current, baseline)
    assert diff["new_failures"] == []
    assert diff["fixed"] == ["a"]
    assert diff["regressed"] is False
    assert diff["pass_rate_delta"] == pytest.approx(1.0)

    same = _report_dict([("a", "passed", None)], pass_rate=1.0)
    diff_same = compare_reports(same, same)
    assert diff_same["new_failures"] == []
    assert diff_same["fixed"] == []
    assert diff_same["regressed"] is False


def test_compare_reports_avg_score_delta_and_accepts_report_objects():
    baseline = _report_dict([("a", "passed", 0.4)], avg_score=0.4)
    current = _report_dict([("a", "passed", 0.7)], avg_score=0.7)
    diff = compare_reports(current, baseline)
    assert diff["avg_score_delta"] == pytest.approx(0.3)
    assert diff["baseline_avg_score"] == pytest.approx(0.4)
    assert diff["current_avg_score"] == pytest.approx(0.7)

    report = build_report([CaseResult(id="a", kind="agent", status="passed", score=0.7)])
    diff = compare_reports(report, baseline)
    assert diff["new_failures"] == []
    assert diff["regressed"] is False


def test_compare_reports_rejects_invalid_baseline():
    with pytest.raises(EvalError):
        compare_reports(_report_dict([("a", "passed", None)]), {"results": []})
    with pytest.raises(EvalError):
        compare_reports(_report_dict([("a", "passed", None)]), {"summary": {}, "results": "x"})


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_help_does_not_require_keys(monkeypatch, capsys):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("EVAL_API_KEY", raising=False)
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    assert "--dataset" in capsys.readouterr().out


def test_cli_run_with_injected_gateway_writes_report(tmp_path):
    dataset = write_jsonl(
        tmp_path / "ds.jsonl", [agent_case_data(id="a1"), agent_case_data(id="a2")]
    )
    out = tmp_path / "report.json"
    gateway = FakeGateway([LLMResponse(content="你好"), LLMResponse(content="你好呀")])
    code = main(
        ["--dataset", str(dataset), "--out", str(out)],
        gateway=gateway,
        config=llm_config(),
    )
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["summary"]["total"] == 2
    assert payload["summary"]["passed"] == 2
    assert payload["summary"]["pass_rate"] == 1.0
    assert [item["id"] for item in payload["results"]] == ["a1", "a2"]


def test_cli_compare_detects_new_failure_and_exit_code(tmp_path):
    dataset = write_jsonl(tmp_path / "ds.jsonl", [agent_case_data(id="a1")])
    baseline = tmp_path / "baseline.json"
    first = main(
        ["--dataset", str(dataset), "--out", str(baseline)],
        gateway=FakeGateway([LLMResponse(content="你好")]),
        config=llm_config(),
    )
    assert first == 0

    bad = tmp_path / "bad.json"
    code = main(
        ["--dataset", str(dataset), "--out", str(bad), "--compare", str(baseline)],
        gateway=FakeGateway([LLMResponse(content="错误的回答")]),
        config=llm_config(),
    )
    assert code == 1
    payload = json.loads(bad.read_text(encoding="utf-8"))
    assert payload["compare"]["regressed"] is True
    assert payload["compare"]["new_failures"] == ["a1"]
    assert payload["compare"]["pass_rate_delta"] == pytest.approx(-1.0)

    allowed = tmp_path / "allowed.json"
    code = main(
        [
            "--dataset",
            str(dataset),
            "--out",
            str(allowed),
            "--compare",
            str(baseline),
            "--allow-regression",
        ],
        gateway=FakeGateway([LLMResponse(content="错误的回答")]),
        config=llm_config(),
    )
    assert code == 0


def test_cli_compare_known_failure_not_new_still_zero(tmp_path):
    dataset = write_jsonl(tmp_path / "ds.jsonl", [agent_case_data(id="a1")])
    baseline = tmp_path / "baseline.json"
    code = main(
        ["--dataset", str(dataset), "--out", str(baseline)],
        gateway=FakeGateway([LLMResponse(content="错误")]),
        config=llm_config(),
    )
    assert code == 1  # 无 baseline 时有失败即非 0

    out = tmp_path / "report.json"
    code = main(
        ["--dataset", str(dataset), "--out", str(out), "--compare", str(baseline)],
        gateway=FakeGateway([LLMResponse(content="还是错误")]),
        config=llm_config(),
    )
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["compare"]["new_failures"] == []
    assert payload["compare"]["regressed"] is False


def test_cli_filter_and_limit(tmp_path):
    dataset = write_jsonl(
        tmp_path / "ds.jsonl",
        [
            agent_case_data(id="case-1", expected=None),
            agent_case_data(id="case-2", expected=None),
            agent_case_data(id="case-3", expected=None),
        ],
    )
    out = tmp_path / "report.json"
    code = main(
        ["--dataset", str(dataset), "--out", str(out), "--filter", "case-1,case-3", "--dry-run"]
    )
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert [item["id"] for item in payload["results"]] == ["case-1", "case-3"]

    code = main(
        [
            "--dataset",
            str(dataset),
            "--out",
            str(out),
            "--filter",
            "agent",
            "--limit",
            "2",
            "--dry-run",
        ]
    )
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert [item["id"] for item in payload["results"]] == ["case-1", "case-2"]


def test_cli_dry_run_on_example_dataset_without_keys(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("EVAL_API_KEY", raising=False)
    example = Path(__file__).resolve().parents[1] / "evals" / "datasets" / "example.jsonl"
    cases = load_dataset(example)
    assert {"agent", "tool", "rag"} <= {case.kind for case in cases}

    out = tmp_path / "report.json"
    code = main(["--dataset", str(example), "--out", str(out), "--dry-run"])
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["summary"]["total"] == len(cases)
    assert payload["summary"]["failed"] == 0
    assert any(item["kind"] == "rag" and item["status"] == "passed" for item in payload["results"])
    assert any(
        item["kind"] == "agent" and item["status"] == "skipped" for item in payload["results"]
    )


def test_cli_rag_only_runs_without_keys(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("EVAL_API_KEY", raising=False)
    dataset = write_jsonl(tmp_path / "rag.jsonl", [rag_case_data()])
    out = tmp_path / "report.json"
    code = main(["--dataset", str(dataset), "--out", str(out)])
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["results"][0]["status"] == "passed"


def test_cli_requires_key_for_agent_case(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("EVAL_API_KEY", raising=False)
    dataset = write_jsonl(tmp_path / "ds.jsonl", [agent_case_data()])
    out = tmp_path / "report.json"
    code = main(["--dataset", str(dataset), "--out", str(out)])
    assert code == 2
    assert "DEEPSEEK_API_KEY" in capsys.readouterr().err
    assert not out.exists()


def test_cli_judge_path_with_injected_gateways(tmp_path):
    dataset = write_jsonl(
        tmp_path / "ds.jsonl",
        [
            agent_case_data(
                id="fb-1",
                expected=None,
                metadata={"source": "feedback", "comment": "答错了"},
            )
        ],
    )
    out = tmp_path / "report.json"
    code = main(
        ["--dataset", str(dataset), "--out", str(out), "--judge"],
        gateway=FakeGateway([LLMResponse(content="回答")]),
        config=llm_config(),
        judge_gateway=FakeGateway([LLMResponse(content='{"score": 0.8, "reason": "ok"}')]),
    )
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    result = payload["results"][0]
    assert result["status"] == "passed"
    assert result["score"] == pytest.approx(0.8)
    assert payload["summary"]["avg_score"] == pytest.approx(0.8)


def test_cli_malformed_baseline_returns_2(tmp_path):
    dataset = write_jsonl(tmp_path / "rag.jsonl", [rag_case_data()])
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    out = tmp_path / "report.json"
    code = main(["--dataset", str(dataset), "--out", str(out), "--compare", str(bad)])
    assert code == 2
    assert not out.exists()


def test_run_cases_convenience_returns_report():
    import asyncio

    cases = [parse_case(agent_case_data())]
    report = asyncio.run(
        run_cases(
            cases,
            gateway=FakeGateway([LLMResponse(content="你好")]),
            config=llm_config(),
        )
    )
    assert report.summary["passed"] == 1
    assert isinstance(schema.Report, type)
    assert runner.EvalRunner is EvalRunner
