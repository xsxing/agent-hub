# Tasks

## 1. 数据模型与数据库迁移

- [x] 1.1 在 `agent-runtime/agent_runtime/models.py` 新增 `Workspace` ORM（`id`/`user_id`/`name`/`is_default`/`created_at`/`updated_at`）与 `(user_id, name)` 唯一约束；`ChatSession` 增加 `workspace_id`、`updated_at`，`as_dict` 输出 `workspace_id`。验证：模型导入成功，`uv run pytest -q tests/test_agent_framework_models.py` 通过。
- [x] 1.2 生成 Alembic 迁移：创建 `workspaces` 与默认工作区部分唯一索引，添加可空 `sessions.workspace_id`/`updated_at`，按 `DISTINCT sessions.user_id` 回填默认工作区，再设 NOT NULL、FK 与 `(workspace_id, updated_at)` 索引。验证：临时库 `uv run alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head` 成功、`downgrade -1` 可回滚；迁移测试覆盖有会话用户、无会话用户。
- [x] 1.3 删除旧兼容产物：移除 `scripts/migrate_legacy_workspaces.py` 与其测试；确认代码中没有旧按会话目录的读取/迁移路径。验证：`rg 'migrate_legacy_workspaces|legacy/<session_id>' scripts agent-runtime tests` 无命中（文档说明除外）。
- [x] 1.4 更新 README 与 `docs/agent-framework.md` 的存储布局、DB 回填与回滚步骤，并说明旧按会话目录不迁移、不再读取、由运维手动清理。验证：文档命令按顺序可执行，且不再引用迁移脚本。

## 2. 工作区服务与 REST API

- [x] 2.1 新增 `agent_runtime/workspaces/service.py`：`ensure_default_workspace`（并发安全）、工作区列表/创建/重命名/删除、所有权校验、大小写不敏感的名称冲突。验证：新增 `tests/test_workspace_management.py`，覆盖默认工作区并发创建、重名、跨用户 404。
- [x] 2.2 在 `app.py` 注册工作区 CRUD：`GET/POST /api/workspaces`、`PATCH/DELETE /api/workspaces/{id}`；删除要求 `confirm_name`，默认工作区 409，返回删除计数。验证：API 测试覆盖成功、名称不符 400、默认 409、404、未认证 401。
- [x] 2.3 实现会话归属：`ChatBody.workspace_id`；新会话解析默认/指定工作区；已有会话不一致返回 400 `workspace_mismatch`；新增 `GET /api/agents/{name}/chat/{sid}` 元数据、`GET /api/workspaces/{id}/sessions`、`PATCH /api/agents/{name}/chat/{sid}/workspace`。验证：测试覆盖不传 workspace_id 落默认、指定工作区、跨用户 404、移动后归属变化、列表排序与标题。
- [x] 2.4 新增 `agent_runtime/workspaces/files.py` 与文件路由：目录列表、多文件上传、下载、删除、用量；复用路径校验与配额，上传在工作区行锁内完成。验证：测试覆盖列表/上传/下载/删除、路径穿越、符号链接逃逸、单文件/总量/文件数超限、跨用户 404、空目录与非空目录递归删除。
- [x] 2.5 更新 `README.md` API 表与 `docs/agent-framework.md`：工作区、会话归属、文件 API、错误码与权限。验证：`rg '/api/workspaces|workspace_mismatch|default_workspace_undeletable' README.md docs/agent-framework.md` 命中且与实现一致。

## 3. 工作区作用域（Agent Runtime + Sandbox）

- [x] 3.1 `framework/workspace.py`：`Workspace` MUST 携带 `workspace_id`，路径固定为 `<user_id>/workspaces/<workspace_id>`；新增 `_validate_workspace_id`；校验 `ctx.workspace_id` 与所有者；不保留旧会话路径。验证：`tests/test_agent_workspace.py` 覆盖同工作区共享、跨工作区/跨用户拒绝、缺少 workspace_id 被拒绝。
- [x] 3.2 `framework/tools.py` 的 `ToolContext` 增加 `workspace_id`；`app.py` 的 `_agent_with_workspace` 从会话行解析工作区并传入；`SandboxToolSource` 请求携带 `workspace_id`。验证：测试断言 sandbox payload 与工具上下文包含正确 `workspace_id`。
- [x] 3.3 `sandbox/service.py` 的 `ToolRequest` 要求 `workspace_id`；`docker_sandbox.py` 固定使用 `(user_id, "workspace", workspace_id)` 键、挂载 `<user_id>/workspaces/<workspace_id>`、labels 与容器名；删除 legacy session 作用域。验证：`tests/test_sandbox_service.py` 覆盖 workspace 容器参数、挂载路径、复用、跨工作区隔离、缺少 workspace_id 被拒绝。
- [x] 3.4 更新 `tests/test_agent_workspace_sandbox.py`：同一工作区两个会话共享文件、不同工作区隔离、工具开关关闭时无工具、sandbox 故障降级。验证：`uv run pytest -q tests/test_agent_workspace.py tests/test_agent_workspace_sandbox.py tests/test_sandbox_service.py` 通过。
- [x] 3.5 更新 README / `docs/agent-framework.md` 的 sandbox 与工作区说明（按工作区挂载、workspace_id 必填、部署顺序；不保留旧 session 作用域）。验证：文档描述与测试中的实际挂载/labels 一致。

## 4. 删除级联与保留清理

- [x] 4.1 实现工作区删除服务：事务内删除工作区（CASCADE 会话子表），删除工作区目录；LangGraph thread 优先 `adelete_thread`，否则按 `thread_id` 删 checkpoint 表；返回会话/文件计数。验证：新增测试覆盖级联删除、默认 409、名称不符、thread 清理、目录删除。
- [x] 4.2 更新 `scripts/cleanup_agent_data.py`：不再删除仍存在的工作区目录；清理已删除工作区的孤儿目录与过期会话数据；补充 dry-run/日志。验证：脚本演练覆盖“存在工作区保留、孤儿目录删除”。
- [x] 4.3 更新保留清理文档与 README 运维段落。验证：文档中的清理命令与行为一致。

## 5. 前端工作区壳层

- [x] 5.1 新增 `web-console/src/api/workspaces.js` 与 `stores/workspace.js`：CRUD、会话列表/移动、文件列表/上传/下载/删除、选中工作区持久化与 query 同步。验证：`cd web-console && npm run build` 通过；手工核对请求路径与 payload。
- [x] 5.2 新增 `WorkspaceSidebar.vue` 并接入 `ChatView.vue`、`ResumeView.vue`、`AgentView.vue`：工作区切换、会话列表、新建会话、移动会话入口、窄屏折叠。验证：`npm run build`；浏览器中切换工作区只显示对应会话，刷新保持。
- [x] 5.3 新增 `WorkspaceFilesDrawer.vue`：面包屑、列表、上传/下载/删除、配额与错误状态。验证：`npm run build`；浏览器上传/下载/删除成功，空目录与超配额提示正确。
- [x] 5.4 新增 `WorkspaceDeleteDialog.vue`：显示会话/文件计数，要求输入名称；默认工作区禁用删除；提供移动会话入口。验证：浏览器中名称不匹配按钮禁用、默认工作区无删除入口、删除后切回默认工作区。
- [x] 5.5 会话状态：不读取旧 localStorage 会话键；用 `?workspace=&session=` 与 store 加载会话；新建会话首次发送带 `workspace_id`；无效/跨工作区会话显示错误并回到新会话。验证：刷新后保持当前工作区与会话；新会话出现在侧栏；旧键不被使用。
- [x] 5.6 更新 `web-console/README.md` 与页面说明（工作区侧栏、文件浏览、删除确认）。验证：文档步骤可在浏览器复现。

## 6. 集成、验收与回归

- [x] 6.1 扩展 `tests/test_agent_integration.py` 或新增集成测试：同一工作区两个会话共享文件、不同工作区隔离、删除工作区级联删除会话与文件、聊天不传 `workspace_id` 落默认。验证：`uv run pytest -q` 对应用例通过。
- [x] 6.2 运行完整校验：`uv run pytest -q`、`uv run ruff check .`、`uv run mypy`、`cd web-console && npm run build`。验证：全部通过，无新增告警。
- [x] 6.3 浏览器验收（本机或远端）：登录 → 默认工作区 → 新建工作区 → 上传文件 → 新建会话并让 agent 读取文件（工作区工具开启时）→ 同工作区第二个会话看到同一文件 → 移动会话 → 删除工作区需输入名称 → 删除后会话与文件消失。验证：截图/录屏或测试记录。

## Workflow follow-up

- Archive the change after implementation and review are complete.
- Verify the archived specs include `workspace-management` / `workspace-console` and the modified `agent-workspace` / `workspace-sandbox` / `agent-persistence` requirements.
