"""离线评测回归工具（Eval Regression Harness）。

只读复用 ``agent_runtime`` 的 LLM 网关与 agent 注册表；不写数据库、不触发审批、
不修改线上运行时行为。
"""

from __future__ import annotations
