# Proposal

## Why

工作区目前只是每个会话背后隐藏的隔离目录：用户看不到、不能跨会话复用文件，前端也没有"工作区"概念；`/chat`、`/resume` 与 `/agents` 的会话一多就无法按项目组织。需要把工作区提升为用户可见的一级对象，让会话、文件与 agent 运行围绕同一个工作区组织——这也是 ChatGPT Projects / Claude Projects 等产品的通行做法。

## What Changes

- 新增一级 `workspaces` 实体（个人所有）：创建、重命名、列出、删除；每个用户有一个不可删除的**默认工作区**。
- **BREAKING** 会话必须归属工作区：`sessions.workspace_id` 为 NOT NULL 外键；旧会话回填到所属用户的默认工作区；旧按会话目录不再读取、不迁移，由运维手动清理。
- 工作区成为**存储与 sandbox 隔离单元**：文件位于 `<workspace_root>/<user_id>/workspaces/<workspace_id>`；同一工作区的所有会话共享文件；sandbox 容器按 `(user_id, workspace_id)` 复用并只挂载该工作区目录。
- 新增工作区文件 API：目录列表、上传、下载、删除文件/目录；沿用现有单文件/总量/文件数配额与路径越界防护。文件浏览**不依赖**工作区工具开关。
- 新增会话归属 API：工作区下的会话列表、把会话移动到另一个工作区（移出即移入默认工作区）；`POST /api/agents/{name}/chat` 接受 `workspace_id`，缺省解析为默认工作区。
- 删除工作区为**永久级联**：删除其会话、消息、运行/事件/checkpoint/审批/摘要、LangGraph thread 与工作区文件；要求确认工作区名；默认工作区返回 409 不可删除。支持先把会话移动到其他工作区再做删除。
- 工作区工具仍由 `AGENT_WORKSPACE_TOOLS_ENABLED` 与 agent 的 `workspace_tools` 双重控制；未打开时 agent 可聊天，但看不到 Terminal/FileEditor/Glob/Grep。
- 前端重构 `/chat`、`/resume`，并让 `/agents` 使用同一套工作区上下文：新增工作区侧栏（工作区切换、会话列表、新建工作区）、工作区文件浏览与删除二次确认；会话在工作区上下文中创建与打开。
- 保留清理（`AGENT_RETENTION_DAYS`）不再删除仍存在的用户工作区，只清理过期会话数据与已删除工作区的残留。
- 文档、Alembic 迁移、一次性数据迁移脚本与测试同步更新。

## Capabilities

### New Capabilities

- `workspace-management`: 工作区实体与默认工作区、会话归属与移动、工作区文件管理 API、配额与路径安全、所有权/权限、删除级联与旧会话回填/旧目录下线契约。
- `workspace-console`: `/chat`、`/resume`、`/agents` 的工作区侧栏、会话列表、工作区文件浏览器、删除确认与上下文切换等前端行为。

### Modified Capabilities

- `agent-workspace`: 隔离单元从"每个会话"改为"每个工作区"；同工作区会话共享工作区目录；不保留旧会话路径。
- `workspace-sandbox`: sandbox 容器与挂载从 `(user_id, session_id)` 改为 `(user_id, workspace_id)`；labels、容器复用与清理语义随之调整。
- `agent-persistence`: 保留清理不得删除仍存在的用户工作区或其文件；只清理过期会话数据与已删除工作区的残留。

## Impact

- 后端 `agent-runtime`：新增 `agent_runtime/workspaces/`（ORM、API、文件服务、迁移辅助）、`models.py`、`history.py`、`app.py`、`framework/workspace.py`、`framework/tools.py`（`ToolContext` 增加 `workspace_id`）、Alembic 迁移、`scripts/cleanup_agent_data.py`、一次性迁移脚本。
- `sandbox/`：`service.py`、`docker_sandbox.py`、必要的 `runtime/workspace_ops.py` 调整；容器 labels、容器名、挂载路径与回收逻辑。
- 前端 `web-console/`：新增 `components/WorkspaceSidebar.vue`、`views/WorkspaceView.vue`（或等价详情页）、文件浏览器、`api/workspaces.js`、`stores/workspace.js`、路由与 `App.vue`、`ChatView.vue`、`ResumeView.vue`、`AgentView.vue`、`composables/useConversation.js`。
- 数据：新表 `workspaces`；`sessions.workspace_id` NOT NULL + 外键 + 索引；迁移按 `sessions.user_id` 回填默认工作区。
- 配置：`AGENT_WORKSPACE_ROOT` 布局变化（`<user_id>/workspaces/<workspace_id>`）；现有 `AGENT_MAX_FILE_BYTES`、`AGENT_MAX_WORKSPACE_BYTES`、`AGENT_MAX_WORKSPACE_FILES` 的作用域从"每会话"变为"每工作区"；工作区工具开关沿用。
- 兼容性：聊天 API 不传 `workspace_id` 时仍落到默认工作区；旧会话回填默认工作区；旧按会话目录不迁移、不再读取，需要运维手动清理。
- 运维：Alembic 迁移后旧按会话目录保持原状、不再被读取；清理脚本与 compose 卷说明更新。
