"""点踩反馈回归用例：导出格式与离线重跑语义（issue #8）。"""

from __future__ import annotations

from pathlib import Path

from agent_runtime.framework.llm import LLMConfig, LLMResponse

from evals.runner import EvalRunner
from evals.schema import parse_case
from tests.fakes import FakeGateway


class ScriptedGateway(FakeGateway):
    """按输出文本脚本化返回，复用 fakes.FakeGateway 的记录能力。"""

    def __init__(self, outputs: list[str]):
        super().__init__([LLMResponse(content=item) for item in outputs])


def _config() -> LLMConfig:
    return LLMConfig(
        provider="eval",
        base_url="http://eval.invalid",
        api_key="",
        model="eval-model",
        temperature=0.0,
    )


def _exported_case(expected: dict) -> dict:
    return {
        "id": "feedback-45",
        "kind": "agent",
        "agent": "chat",
        "input": {
            "messages": [
                {
                    "role": "user",
                    "content": "订单 ORD-042 已作废，改发 ORD-057。只输出有效订单号。",
                }
            ]
        },
        "expected": expected,
        "metadata": {
            "source": "feedback",
            "rating": "down",
            "comment": "旧号已经作废",
            "session_id": "s-1",
            "message_id": 12,
            "feedback_id": 45,
            "created_at": "2026-12-22T00:00:00+00:00",
            "bad_answer": "ORD-042",
            "reference_answer": "ORD-057",
            "regression_rule": "equals",
        },
    }


async def test_exported_order_case_fails_old_answer_and_passes_reference_without_skipped():
    case = parse_case(_exported_case({"equals": "ORD-057"}))
    assert case.expected is not None
    assert case.expected.equals == "ORD-057"
    # 旧回答与参考答案只留在评分侧 metadata，不进入模型输入
    assert [m["role"] for m in case.input.messages] == ["user"]
    assert case.metadata["bad_answer"] == "ORD-042"
    assert case.metadata["reference_answer"] == "ORD-057"

    # 关闭模型裁判：旧回答失败、新回答通过，两次都不应是 skipped
    old_gateway = ScriptedGateway(["ORD-042"])
    new_gateway = ScriptedGateway(["ORD-057"])
    old_report = await EvalRunner(gateway=old_gateway, config=_config(), judge=False).run([case])
    new_report = await EvalRunner(gateway=new_gateway, config=_config(), judge=False).run([case])

    old_result = old_report.results[0]
    new_result = new_report.results[0]
    assert old_result.status == "failed"
    assert new_result.status == "passed"
    assert old_result.status != "skipped"
    assert new_result.status != "skipped"
    # 模型输入只有原题与上文，没有旧回答/参考答案的额外消息
    assert [m["role"] for m in old_gateway.seen[0]["messages"]] == ["system", "user"]
    assert [m["role"] for m in new_gateway.seen[0]["messages"]] == ["system", "user"]


async def test_exported_case_regex_and_contains_rules_work(tmp_path: Path):
    cases_path = tmp_path / "regression.jsonl"
    lines = [
        _exported_case({"regex": "^ORD-057$"}),
        {
            **_exported_case({"contains": ["ORD-057"]}),
            "id": "feedback-46",
        },
    ]
    import json

    cases_path.write_text("\n".join(json.dumps(item) for item in lines) + "\n", encoding="utf-8")

    from evals.schema import load_dataset

    cases = load_dataset(cases_path)
    gateway = ScriptedGateway(["ORD-057", "ORD-057"])
    report = await EvalRunner(gateway=gateway, config=_config(), judge=False).run(cases)
    assert [result.status for result in report.results] == ["passed", "passed"]

    # regex 规则也能抓住错误回答
    bad_gateway = ScriptedGateway(["ORD-042", "ORD-042"])
    bad_report = await EvalRunner(gateway=bad_gateway, config=_config(), judge=False).run(cases)
    assert [result.status for result in bad_report.results] == ["failed", "failed"]
