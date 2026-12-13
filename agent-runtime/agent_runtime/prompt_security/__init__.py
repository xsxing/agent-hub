"""提示词注入防护：统一安全策略、不可信数据封装与内容清理。"""

from .envelope import DataBlock, TrustLevel, wrap_data
from .policy import (
    SECURITY_POLICY,
    SECURITY_POLICY_HEADING,
    apply_prompt_security,
    compose_security_prompt,
)
from .sanitize import escape_boundary_tags, strip_dangerous_controls, truncate

__all__ = [
    "DataBlock",
    "SECURITY_POLICY",
    "SECURITY_POLICY_HEADING",
    "TrustLevel",
    "apply_prompt_security",
    "compose_security_prompt",
    "escape_boundary_tags",
    "strip_dangerous_controls",
    "truncate",
    "wrap_data",
]
