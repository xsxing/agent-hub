# Proposal

## Why

上下文压缩虽然已有自动触发，但前端仍以「立即压缩」按钮为主要入口，用户会认为必须手动操作；会话列表标题只是首条用户消息的机械截断，长会话难以辨认。需要把压缩收敛为纯自动路径，并让 AI 为每个会话生成可编辑的短标题。

## What Changes

- **BREAKING** 移除用户手动压缩入口：删除前端「立即压缩」按钮与 `POST /api/agents/<name>/chat/<sid>/compact`；自动压缩成为唯一用户可见路径（达到阈值后、下一次模型调用前自动执行）。
- 上下文面板改为展示自动压缩状态、占用比例与摘要，不再提供手动按钮；压缩仍写入 `context_compressed` 事件与摘要。
- 新增 `sessions.title`（可空）与 Alembic 迁移；首轮成功运行后，使用当前生效模型根据首条用户消息与助手回复生成短标题（默认 ≤30 字符），不阻塞回复。
- 标题生成失败/超时保留首条用户消息回退，不返回 5xx；已有会话无标题时继续使用回退。
- 新增 `PATCH /api/agents/<name>/chat/<sid>/title` 手动重命名；自动生成使用 `WHERE title IS NULL`，不得覆盖手动标题。
- 会话列表与元数据优先返回存储标题，否则回退首条用户消息；前端侧栏与聊天标题展示 AI 标题，并提供改名入口。
- 新增配置：`AGENT_SESSION_TITLE_ENABLED`（默认 true）、`AGENT_SESSION_TITLE_MAX_CHARS`（默认 30）、`AGENT_SESSION_TITLE_TIMEOUT`（默认 10 秒）。
- 文档、迁移、测试同步更新。

## Capabilities

### New Capabilities

- `session-titles`: AI 自动生成会话标题、标题持久化与回退、手动重命名 API、配置与失败降级。

### Modified Capabilities

- `context-compression`: 自动压缩成为唯一用户可见路径，移除手动压缩接口与按钮；自动触发、摘要持久化与前端状态展示保持。
- `workspace-management`: 会话列表与元数据标题改为优先读取存储的 AI 标题，缺失时回退首条用户消息。

## Impact

- 后端 `agent-runtime`：`app.py`（移除手动压缩路由/处理、标题生成与重命名路由、会话列表/元数据标题读取）、`models.py`（`sessions.title`）、Alembic 迁移、`context/api.py`（移除 `/compact`）、新增标题生成辅助模块、相关测试。
- 前端 `web-console`：`ContextPanel.vue`（移除手动按钮、展示自动压缩状态）、`useConversation.js` / `api/agent.js`（移除手动压缩；新增标题字段与重命名）、`WorkspaceSidebar.vue`、新增 `SessionRenameDialog.vue`、`useWorkspacePanels.js` / `useWorkspaceShell.js`、`ChatView.vue` / `AgentChat.vue` / `ResumeView.vue`。
- 数据：`sessions.title` 可空列；已有会话不回填，继续走首条消息回退。
- API：移除 `POST /api/agents/<name>/chat/<sid>/compact`；新增 `PATCH /api/agents/<name>/chat/<sid>/title`；会话列表/元数据 `title` 语义变化。
- 文档与测试：README、`docs/agent-framework.md`、`web-console/README.md`；上下文压缩与标题生成/重命名的单元、集成与浏览器验收。
