"""管理看板聚合查询：只读 PostgreSQL 现有表（agent_runs / agent_events /
llm_usage / agent_approvals），不依赖外部 TSDB。

约定：
- 时间区间为 ``[start, end)``，调用方负责校验并转成 UTC；
- 运行指标来自 ``agent_runs``（按 ``started_at`` 过滤），费用与 token 总量
  优先使用 ``llm_usage``（按 ``created_at`` 过滤），无数值时回退运行指标；
- 工具指标来自 ``agent_events`` 的 ``tool_result`` 事件；
- 审批指标来自 ``agent_approvals`` 的 ``decided_at``，``expired`` 归入 rejected。
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

from sqlalchemy import Float, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import AgentApproval, AgentEvent, AgentRun, LlmUsage

TIMESERIES_GROUP_BY = ("model", "agent", "user")
TIMESERIES_INTERVALS = ("day",)


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _to_int(value: Any) -> int:
    if value is None:
        return 0
    try:
        return int(float(value))
    except TypeError, ValueError:
        return 0


def _percentile(values: list[float], quantile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _json_text(column: Any, key: str) -> Any:
    return func.jsonb_extract_path_text(column, key)


async def _tool_stats(
    session: AsyncSession,
    *,
    start: dt.datetime,
    end: dt.datetime,
) -> list[dict[str, Any]]:
    tool_expr = func.coalesce(_json_text(AgentEvent.payload, "tool_name"), "unknown")
    ok_text = func.lower(func.coalesce(_json_text(AgentEvent.payload, "ok"), "true"))
    failed_expr = case((ok_text.in_(("false", "0")), 1), else_=0)
    duration_text = _json_text(AgentEvent.payload, "duration_ms")
    duration_expr = case(
        (duration_text.is_not(None), cast(duration_text, Float)),
        else_=None,
    )
    rows = await session.execute(
        select(
            tool_expr.label("tool"),
            func.count(AgentEvent.id).label("calls"),
            func.coalesce(func.sum(failed_expr), 0).label("failures"),
            func.avg(duration_expr).label("avg_duration_ms"),
        )
        .where(
            AgentEvent.kind == "tool_result",
            AgentEvent.created_at >= start,
            AgentEvent.created_at < end,
        )
        .group_by(tool_expr)
        .order_by(tool_expr)
    )
    tools: list[dict[str, Any]] = []
    for tool, calls, failures, avg_duration in rows.all():
        call_count = _to_int(calls)
        failure_count = _to_int(failures)
        avg_ms = _to_float(avg_duration)
        tools.append(
            {
                "tool": (str(tool).strip() or "unknown") if tool is not None else "unknown",
                "calls": call_count,
                "failures": failure_count,
                "failure_rate": (failure_count / call_count) if call_count else 0.0,
                "avg_duration_ms": avg_ms,
            }
        )
    return tools


async def observability_tools(
    session: AsyncSession,
    *,
    start: dt.datetime,
    end: dt.datetime,
) -> list[dict[str, Any]]:
    """按工具返回成功/失败次数与平均耗时。"""
    return await _tool_stats(session, start=start, end=end)


async def observability_overview(
    session: AsyncSession,
    *,
    start: dt.datetime,
    end: dt.datetime,
) -> dict[str, Any]:
    """聚合区间内的运行、延迟、token/费用、工具与审批概览。"""
    run_window = (AgentRun.started_at >= start, AgentRun.started_at < end)
    status_rows = await session.execute(
        select(AgentRun.status, func.count(AgentRun.id))
        .where(*run_window)
        .group_by(AgentRun.status)
    )
    status_counts = {str(status): _to_int(count) for status, count in status_rows.all()}
    total_runs = sum(status_counts.values())
    runs = {
        "total": total_runs,
        "completed": status_counts.get("completed", 0),
        "error": status_counts.get("error", 0),
        "cancelled": status_counts.get("cancelled", 0),
        "loop_cap": status_counts.get("loop_cap", 0),
        "quota_exceeded": status_counts.get("quota_exceeded", 0),
    }

    metric_rows = await session.execute(
        select(
            _json_text(AgentRun.metrics, "latency_ms"),
            _json_text(AgentRun.metrics, "llm_retries"),
            _json_text(AgentRun.metrics, "llm_fallbacks"),
            _json_text(AgentRun.metrics, "prompt_tokens"),
            _json_text(AgentRun.metrics, "completion_tokens"),
            _json_text(AgentRun.metrics, "cache_hit_tokens"),
        ).where(*run_window)
    )
    latencies: list[float] = []
    llm_retries = 0
    llm_fallbacks = 0
    run_prompt = 0
    run_completion = 0
    run_cached = 0
    for row in metric_rows.all():
        latency = _to_float(row[0])
        if latency is not None:
            latencies.append(latency)
        llm_retries += _to_int(row[1])
        llm_fallbacks += _to_int(row[2])
        run_prompt += _to_int(row[3])
        run_completion += _to_int(row[4])
        run_cached += _to_int(row[5])

    avg_latency = round(sum(latencies) / len(latencies), 3) if latencies else None
    p95 = _percentile(latencies, 0.95)
    p95_latency = round(p95, 3) if p95 is not None else None

    usage_row = (
        await session.execute(
            select(
                func.count(LlmUsage.id),
                func.coalesce(func.sum(LlmUsage.prompt_tokens), 0),
                func.coalesce(func.sum(LlmUsage.completion_tokens), 0),
                func.coalesce(func.sum(LlmUsage.cached_tokens), 0),
                func.coalesce(func.sum(LlmUsage.cost_usd), 0),
            ).where(LlmUsage.created_at >= start, LlmUsage.created_at < end)
        )
    ).one()
    usage_count = _to_int(usage_row[0])
    if usage_count > 0:
        prompt_tokens = _to_int(usage_row[1])
        completion_tokens = _to_int(usage_row[2])
        cached_tokens = _to_int(usage_row[3])
    else:
        prompt_tokens = run_prompt
        completion_tokens = run_completion
        cached_tokens = run_cached
    cost_usd = round(_to_float(usage_row[4]) or 0.0, 6)

    approval_rows = await session.execute(
        select(AgentApproval.status, func.count(AgentApproval.id))
        .where(
            AgentApproval.decided_at.is_not(None),
            AgentApproval.decided_at >= start,
            AgentApproval.decided_at < end,
        )
        .group_by(AgentApproval.status)
    )
    approvals = {"approved": 0, "rejected": 0, "cancelled": 0}
    decided_approvals = 0
    for status, count in approval_rows.all():
        value = _to_int(count)
        decided_approvals += value
        if status == "approved":
            approvals["approved"] += value
        elif status in ("rejected", "expired"):
            approvals["rejected"] += value
        elif status == "cancelled":
            approvals["cancelled"] += value
    if decided_approvals == 0:
        # 审批表无记录时回退到 approval_resolved 扩展事件，兼容仅落事件的历史数据。
        decision_text = _json_text(AgentEvent.payload, "decision")
        event_rows = await session.execute(
            select(decision_text, func.count(AgentEvent.id))
            .where(
                AgentEvent.kind == "approval_resolved",
                AgentEvent.created_at >= start,
                AgentEvent.created_at < end,
            )
            .group_by(decision_text)
        )
        for decision, count in event_rows.all():
            value = _to_int(count)
            normalized = str(decision or "").lower()
            if normalized in ("approve", "approved"):
                approvals["approved"] += value
            elif normalized in ("reject", "rejected", "deny", "denied", "expired"):
                approvals["rejected"] += value
            elif normalized in ("cancel", "cancelled", "canceled"):
                approvals["cancelled"] += value

    return {
        "runs": runs,
        "error_rate": (runs["error"] / total_runs) if total_runs else 0.0,
        "latency_ms": {"avg": avg_latency, "p95": p95_latency},
        "tokens": {
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "cached": cached_tokens,
        },
        "cost_usd": cost_usd,
        "tools": await _tool_stats(session, start=start, end=end),
        "approvals": approvals,
        "llm_retries": llm_retries,
        "llm_fallbacks": llm_fallbacks,
    }


async def usage_timeseries(
    session: AsyncSession,
    *,
    start: dt.datetime,
    end: dt.datetime,
    group_by: str = "model",
    interval: str = "day",
) -> list[dict[str, Any]]:
    """按 UTC 日期（day）分桶聚合 llm_usage。"""
    if interval not in TIMESERIES_INTERVALS:
        raise ValueError("interval 只能为 day")
    if group_by not in TIMESERIES_GROUP_BY:
        raise ValueError("group_by 只能是 model/agent/user")
    group_column = {
        "model": LlmUsage.model,
        "agent": LlmUsage.agent,
        "user": LlmUsage.user_id,
    }[group_by]
    bucket = func.date_trunc("day", func.timezone("UTC", LlmUsage.created_at))
    rows = await session.execute(
        select(
            bucket.label("bucket"),
            group_column.label("group"),
            func.coalesce(func.sum(LlmUsage.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(LlmUsage.completion_tokens), 0).label("completion_tokens"),
            func.coalesce(func.sum(LlmUsage.cost_usd), 0).label("cost_usd"),
            func.count(LlmUsage.id).label("calls"),
        )
        .where(LlmUsage.created_at >= start, LlmUsage.created_at < end)
        .group_by(bucket, group_column)
        .order_by(bucket, group_column)
    )
    result: list[dict[str, Any]] = []
    for bucket_value, group, prompt, completion, cost, calls in rows.all():
        if isinstance(bucket_value, dt.datetime):
            date_text = bucket_value.strftime("%Y-%m-%d")
        else:
            date_text = str(bucket_value)[:10]
        if group_by == "user":
            group_value: Any = _to_int(group)
        else:
            group_value = str(group if group is not None else "unknown")
        result.append(
            {
                "date": date_text,
                "group": group_value,
                "prompt_tokens": _to_int(prompt),
                "completion_tokens": _to_int(completion),
                "cost_usd": round(_to_float(cost) or 0.0, 6),
                "calls": _to_int(calls),
            }
        )
    return result


__all__ = [
    "TIMESERIES_GROUP_BY",
    "TIMESERIES_INTERVALS",
    "observability_overview",
    "observability_tools",
    "usage_timeseries",
]
