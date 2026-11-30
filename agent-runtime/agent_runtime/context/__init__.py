"""上下文压缩：token 估算、模型感知预算、工具清理、累计摘要与降级。

图节点（``prepare_context``）只需要导入 :func:`compress_context`；其余模块在需要
单独测试或展示占用时使用。
"""

from .api import router as router
from .budget import (
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_OUTPUT_RESERVE,
    DEFAULT_TARGET_RATIO,
    DEFAULT_TOOL_RESERVE,
    DEFAULT_TRIGGER_RATIO,
    ContextBudget,
    compute_budget,
    resolve_context_window,
)
from .pruning import CLEANED_PREFIX, TRUNCATED_MARKER, PruneResult, prune_tool_results
from .service import CompressionResult, CompressionStats, SummaryLLM, compress_context
from .summary import (
    SUMMARY_FIELDS,
    SUMMARY_PREFIX,
    SummaryError,
    SummaryParseError,
    build_summary_prompt,
    is_empty_summary,
    is_summary_message,
    merge_summaries,
    normalize_summary,
    parse_summary_response,
    redact_secrets,
    render_summary,
    summary_to_message,
)
from .tokens import (
    TextEstimator,
    TokenCalibration,
    estimate_messages,
    estimate_tokens,
    heuristic_token_count,
)

__all__ = [
    "CLEANED_PREFIX",
    "DEFAULT_CONTEXT_WINDOW",
    "DEFAULT_OUTPUT_RESERVE",
    "DEFAULT_TARGET_RATIO",
    "DEFAULT_TOOL_RESERVE",
    "DEFAULT_TRIGGER_RATIO",
    "SUMMARY_FIELDS",
    "SUMMARY_PREFIX",
    "TRUNCATED_MARKER",
    "CompressionResult",
    "CompressionStats",
    "ContextBudget",
    "PruneResult",
    "SummaryError",
    "SummaryLLM",
    "SummaryParseError",
    "TextEstimator",
    "TokenCalibration",
    "build_summary_prompt",
    "compress_context",
    "compute_budget",
    "estimate_messages",
    "estimate_tokens",
    "heuristic_token_count",
    "is_empty_summary",
    "is_summary_message",
    "merge_summaries",
    "normalize_summary",
    "parse_summary_response",
    "prune_tool_results",
    "redact_secrets",
    "render_summary",
    "resolve_context_window",
    "router",
    "summary_to_message",
]
