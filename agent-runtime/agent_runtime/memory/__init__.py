"""用户级长期记忆模块。

公开接口供 app.py 与 LangGraph 图集成：

- :class:`MemoryService`：列表/新增/编辑/启停/删除、用户总开关、提炼落库与提示词注入。
- :class:`MemoryExtractor`：基于注入的异步 LLM callable 提炼 0-3 条 memory。
- :class:`MemoryStore` / :class:`LangGraphMemoryStore` / :class:`InMemoryMemoryStore`：
  存储抽象与 LangGraph Store 实现（namespace ``(str(user_id), "memories")``）。
- :data:`router`：``/api/memories`` APIRouter，由应用层以 ``get_current_user`` 依赖挂载，
  并在 ``app.state.memory_service`` 注入 :class:`MemoryService`。

用户总开关的 SQL 实现是 :class:`SqlMemorySettingsStore`，使用业务表
``agent_runtime.models.AgentMemorySettings``；集成任务负责挂载路由与初始化 Store。
"""

from .api import current_memory_user, router
from .extraction import (
    DEFAULT_SIMILARITY_THRESHOLD,
    MemoryCandidate,
    MemoryExtractor,
    content_similarity,
    find_similar_memory,
    normalize_content,
)
from .service import (
    MEMORY_CONTEXT_HEADER,
    MemoryContext,
    MemoryError,
    MemoryNotFound,
    MemoryService,
    estimate_tokens,
    memory_enabled_from_env,
)
from .store import (
    MEMORY_KINDS,
    MEMORY_STATUSES,
    InMemoryMemorySettingsStore,
    InMemoryMemoryStore,
    LangGraphMemoryStore,
    MemoryRecord,
    MemorySettings,
    MemorySettingsStore,
    MemoryStore,
    SqlMemorySettingsStore,
    StoreMemorySettingsStore,
    build_settings_store,
    memory_namespace,
    new_memory_id,
    open_postgres_memory_store,
    settings_namespace,
)

__all__ = [
    "DEFAULT_SIMILARITY_THRESHOLD",
    "InMemoryMemorySettingsStore",
    "InMemoryMemoryStore",
    "LangGraphMemoryStore",
    "MEMORY_CONTEXT_HEADER",
    "MEMORY_KINDS",
    "MEMORY_STATUSES",
    "MemoryCandidate",
    "MemoryContext",
    "MemoryError",
    "MemoryExtractor",
    "MemoryNotFound",
    "MemoryRecord",
    "MemoryService",
    "MemorySettings",
    "MemorySettingsStore",
    "MemoryStore",
    "SqlMemorySettingsStore",
    "StoreMemorySettingsStore",
    "build_settings_store",
    "content_similarity",
    "current_memory_user",
    "estimate_tokens",
    "find_similar_memory",
    "memory_enabled_from_env",
    "memory_namespace",
    "new_memory_id",
    "normalize_content",
    "open_postgres_memory_store",
    "router",
    "settings_namespace",
]
