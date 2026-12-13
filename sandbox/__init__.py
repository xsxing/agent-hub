"""Agent Hub 工作区沙箱服务。

sandbox 是唯一挂载 Docker socket 的后端服务：它按 ``(user_id, workspace_id)``
创建/复用隔离容器，在容器内执行 Terminal/FileEditor/Glob/Grep，并通过内部
FastAPI/ASGI HTTP API（``POST /v1/tools/{tool}``）暴露给 agent-runtime。
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
