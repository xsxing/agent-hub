"""命令行入口：``python -m evals.run --dataset ... --out report.json``。

默认严格模式：有 ``--compare`` 时，新增失败或通过率下降返回退出码 1；
无 ``--compare`` 时，存在失败用例返回退出码 1。数据集/参数/IO 错误返回 2；
``--allow-regression`` 可在只观察不阻断的 CI 场景下强制返回 0。
"""

from __future__ import annotations

import argparse
import asyncio
import fnmatch
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agent_runtime.framework.llm import LitellmGateway, LLMConfig, LLMGateway

from .runner import EvalRunner, build_env_llm_config, compare_reports
from .schema import DatasetError, EvalCase, EvalError, Report, load_dataset


def _positive_int(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"必须是正整数，收到 {raw!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"必须是正整数，收到 {value}")
    return value


def _unit_float(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"必须是 0..1 的数字，收到 {raw!r}") from None
    if not 0.0 <= value <= 1.0:
        raise argparse.ArgumentTypeError(f"必须在 0..1 之间，收到 {value}")
    return value


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evals.run",
        description="离线评测回归：读取 JSONL 用例，调用 agent/tool/RAG 评测并输出可比较报告。",
    )
    parser.add_argument("--dataset", required=True, help="JSONL 用例数据集路径")
    parser.add_argument("--out", help="报告 JSON 输出路径（省略则打印到 stdout）")
    parser.add_argument("--compare", help="基线报告 JSON 路径；输出差异并在退化时非 0 退出")
    parser.add_argument("--limit", type=_positive_int, help="仅运行前 N 条用例")
    parser.add_argument(
        "--filter",
        help="子集过滤：逗号分隔的 id glob（如 case-*）、kind 名（agent/tool/rag）或 kind:/id: 前缀",
    )
    parser.add_argument("--judge", action="store_true", help="启用 LLM-as-judge 给 agent 用例评分")
    parser.add_argument(
        "--judge-threshold",
        type=_unit_float,
        default=0.5,
        help="judge 通过阈值（默认 0.5）",
    )
    parser.add_argument(
        "--agent", help="覆盖所有 agent/tool 用例使用的 agent 名（默认用例 agent 或 chat）"
    )
    parser.add_argument(
        "--allow-regression",
        action="store_true",
        help="只报告不阻断：即使存在新增失败/通过率下降/失败用例也返回 0",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="不调用模型（agent/tool 用例标记 skipped）；仍运行离线 RAG 用例",
    )
    return parser


def matches_filter(case: EvalCase, expression: str) -> bool:
    """判断用例是否匹配 --filter 表达式。"""
    patterns = [part.strip() for part in expression.split(",") if part.strip()]
    if not patterns:
        return True
    for pattern in patterns:
        if pattern.startswith("kind:"):
            if case.kind == pattern.split(":", 1)[1].strip():
                return True
            continue
        if pattern.startswith("id:"):
            if fnmatch.fnmatchcase(case.id, pattern.split(":", 1)[1].strip()):
                return True
            continue
        if pattern in ("agent", "tool", "rag"):
            if case.kind == pattern:
                return True
            continue
        if fnmatch.fnmatchcase(case.id, pattern):
            return True
    return False


def load_report_file(path: str | Path) -> dict[str, Any]:
    """读取基线报告；文件/JSON/顶层结构非法时抛 EvalError。"""
    report_path = Path(path)
    try:
        text = report_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise EvalError(f"无法读取基线报告 {report_path}: {exc}") from None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise EvalError(f"基线报告不是合法 JSON {report_path}: {exc.msg}") from None
    if not isinstance(payload, dict):
        raise EvalError(f"基线报告必须是 JSON 对象: {report_path}")
    if not isinstance(payload.get("summary"), dict) or not isinstance(payload.get("results"), list):
        raise EvalError(f"基线报告格式非法（需要 summary 对象与 results 数组）: {report_path}")
    return payload


def _print_human_summary(report: Report, compare: dict[str, Any] | None) -> None:
    summary = report.summary
    extras: list[str] = []
    if "avg_score" in summary:
        extras.append(f"avg_score={float(summary['avg_score']):.4f}")
    if "latency_ms" in summary:
        extras.append(f"latency_ms={float(summary['latency_ms']):.2f}")
    extra_text = f" {' '.join(extras)}" if extras else ""
    print(
        "评测完成: "
        f"total={summary['total']} passed={summary['passed']} failed={summary['failed']} "
        f"skipped={summary['skipped']} pass_rate={float(summary['pass_rate']):.4f}{extra_text}"
    )
    if compare is None:
        return
    print(
        "对比基线: "
        f"pass_rate {float(compare['baseline_pass_rate']):.4f} -> "
        f"{float(compare['current_pass_rate']):.4f} "
        f"(delta {float(compare['pass_rate_delta']):+.4f})"
    )
    if compare.get("avg_score_delta") is not None:
        print(f"平均分变化: {float(compare['avg_score_delta']):+.4f}")
    print(f"新增失败: {compare['new_failures']}")
    print(f"修复用例: {compare['fixed']}")
    print(f"退化: {'是' if compare['regressed'] else '否'}")


def main(
    argv: Sequence[str] | None = None,
    *,
    gateway: LLMGateway | None = None,
    config: LLMConfig | None = None,
    retriever: Any | None = None,
    judge_gateway: LLMGateway | None = None,
    judge_config: LLMConfig | None = None,
) -> int:
    """CLI 入口；返回退出码（0 通过、1 失败/退化、2 参数/数据/IO 错误）。

    可选关键字参数用于测试注入 fake gateway/retriever；正常 CLI 路径不传。
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        agent_override = args.agent
        if agent_override is not None and not str(agent_override).strip():
            raise EvalError("--agent 必须是非空字符串")

        baseline_payload: dict[str, Any] | None = None
        if args.compare:
            baseline_payload = load_report_file(args.compare)

        cases = load_dataset(args.dataset)
        if args.filter:
            cases = [case for case in cases if matches_filter(case, args.filter)]
        if args.limit is not None:
            cases = cases[: args.limit]

        need_llm = (not args.dry_run) and (
            any(case.kind in ("agent", "tool") for case in cases)
            or (args.judge and any(case.kind == "agent" for case in cases))
        )
        run_gateway = gateway
        run_config = config
        if need_llm:
            if run_gateway is None:
                if run_config is None:
                    run_config = build_env_llm_config(require_key=True)
                run_gateway = LitellmGateway()
            elif run_config is None:
                run_config = build_env_llm_config()
        elif run_config is None:
            run_config = build_env_llm_config()

        eval_runner = EvalRunner(
            gateway=run_gateway,
            config=run_config,
            retriever=retriever,
            judge_gateway=judge_gateway,
            judge_config=judge_config if judge_config is not None else config,
            judge=args.judge,
            judge_threshold=args.judge_threshold,
            agent_override=agent_override,
            dry_run=args.dry_run,
        )
        report = asyncio.run(eval_runner.run(cases))

        compare_result: dict[str, Any] | None = None
        if baseline_payload is not None:
            compare_result = compare_reports(report, baseline_payload)
            report = Report(
                summary=report.summary,
                results=report.results,
                compare=compare_result,
            )

        output_path: Path | None = None
        if args.out:
            output_path = Path(args.out)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

        if output_path is None:
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        else:
            _print_human_summary(report, compare_result)

        if args.allow_regression:
            return 0
        if compare_result is not None:
            return 1 if compare_result["regressed"] else 0
        return 1 if report.summary["failed"] > 0 else 0
    except (DatasetError, EvalError, OSError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
