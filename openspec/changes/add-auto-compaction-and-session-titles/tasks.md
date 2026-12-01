# Tasks

## 1. 数据模型与迁移

- [x] 1.1 `agent-runtime/agent_runtime/models.py` 的 `ChatSession` 增加可空 `title` 列，`as_dict` 输出 `title`。验证：`uv run pytest -q tests/test_agent_framework_models.py` 通过。
- [x] 1.2 新增 Alembic revision（`down_revision=f1a2b3c4d5e6`）为 `sessions` 增加 `title TEXT NULL`，不回填。验证：临时库 `upgrade head` / `downgrade -1` 成功；迁移测试覆盖已有会话行升级后 title 为 NULL。
- [x] 1.3 `agent-runtime/agent_runtime/framework/config.py` 增加 `AGENT_SESSION_TITLE_ENABLED`（默认 true）、`AGENT_SESSION_TITLE_MAX_CHARS`（默认 30，≥1）、`AGENT_SESSION_TITLE_TIMEOUT`（默认 10，≥1）；补配置解析测试。验证：`uv run pytest -q tests/test_agent_framework_config.py` 通过。

## 2. 标题生成后端

- [x] 2.1 新增 `agent-runtime/agent_runtime/session_titles.py`：从首条 user 消息与助手回复构造标题 prompt，清洗空白/引号/Markdown/前缀，按配置截断；用 `gateway.chat(..., tools=None)`、低温度、无思考等级并在超时内调用；以 `UPDATE ... WHERE session_id=:sid AND title IS NULL` 条件落库。验证：新增 `tests/test_session_titles.py` 覆盖成功、清洗、空结果、超时、异常与条件更新不覆盖已有标题。
- [x] 2.2 在 `app.py::_handle_agent` 初始完成路径与审批完成路径中，于写入 assistant 消息后调用标题生成；仅当 user 消息数为 1 且标题为空时尝试，捕获全部异常，不改变 run 结果。验证：新增/更新集成测试，首次聊天生成标题、第二次聊天不重复调用、失败仍返回 completed。
- [x] 2.3 测试隔离：共享 fixture 默认设置 `AGENT_SESSION_TITLE_ENABLED=false`，仅在标题专属测试显式开启；修正依赖 gateway 调用次数/脚本顺序的断言。验证：`uv run pytest -q tests/test_agent_langgraph_integration.py tests/test_agent_framework_api.py` 通过，标题专属测试显式启用后通过。

## 3. 标题读取与重命名 API

- [x] 3.1 `GET /api/workspaces/{id}/sessions` 与 `GET /api/agents/{name}/chat/{sid}` 优先返回 `sessions.title`，为空回退首条 user 消息截断，无消息为“新会话”。验证：`tests/test_workspace_management.py` 覆盖 AI 标题、无标题回退、移动后标题不变。
- [x] 3.2 新增 `PATCH /api/agents/{name}/chat/{sid}/title`，体 `{title}`；复用 `_owned_session`，trim 后 1..80 字符，非法 400，跨用户/不存在 404；更新不改变 `updated_at`。验证：新增 API 测试覆盖成功、空/纯空白/超长、跨用户 404、列表/元数据立即反映。
- [x] 3.3 更新 README API 表、`docs/agent-framework.md` 的标题端点、字段与配置说明。验证：`rg 'PATCH /api/agents/.*/title|AGENT_SESSION_TITLE' README.md docs/agent-framework.md` 命中且与实现一致。

## 4. 自动压缩收敛

- [x] 4.1 删除 `context/api.py` 的 `POST /compact`、`app.py` 的 `_compact_context` 与 `app.state.compact_context`；把 `test_context_query_and_manual_compact` 改为只测 `GET /context`，并补一条“模型无 usage 时仍按估算自动压缩”的测试。验证：`uv run pytest -q tests/test_agent_langgraph_integration.py tests/test_context_compression.py` 通过；请求 `/compact` 返回 404/405。
- [x] 4.2 前端删除 `compactAgentContext`、`useConversation` 的 `compacting/compactContext`、`ContextPanel` 的手动按钮与 `compacting` prop；`ContextPanel` 增加「自动压缩」状态，`ChatView`/`ResumeView`/`AgentChat` 去掉 `:compacting`/`@compact`。验证：`cd web-console && npm run build` 通过；页面上下文面板无「立即压缩」。
- [x] 4.3 更新 README、`docs/agent-framework.md`、`web-console/README.md`，删除手动压缩接口/按钮说明，写明自动压缩与状态展示。验证：`rg '立即压缩|POST /api/agents/.*/compact' README.md docs/agent-framework.md web-console/README.md` 无命中（历史说明除外）。

## 5. 前端标题展示与改名

- [x] 5.1 `web-console/src/api/agent.js`（或 `api/workspaces.js`）增加 `renameSession(agent, sessionId, title)`；`stores/workspace.js` 增加对应 action，成功后更新本地会话列表标题。验证：`npm run build` 通过，payload 与后端契约一致。
- [x] 5.2 新增 `SessionRenameDialog.vue`；在 `useWorkspacePanels.js` 增加 rename 弹窗状态/动作；`WorkspaceSidebar` 会话项增加「改名」入口（与「移动」同一悬停动作区，触屏常显），并在 `ChatView`/`ResumeView`/`AgentView` 渲染弹窗。验证：`npm run build` 通过；浏览器中改名后侧栏立即更新。
- [x] 5.3 `ChatView` 标题从当前工作区会话列表读取当前会话标题（缺失时“聊天”），标题以纯文本渲染；`AgentChat`/简历页继续由侧栏展示标题。验证：`npm run build` 通过；首轮回复后聊天标题显示 AI 名称。
- [x] 5.4 更新 `web-console/README.md` 的会话标题、改名入口与自动压缩说明。验证：文档步骤可在浏览器复现。

## 6. 集成、验收与回归

- [x] 6.1 新增/扩展集成测试：首轮聊天生成标题并出现在工作区会话列表；手动改名生效；自动生成不覆盖手动标题；旧会话无标题回退；自动压缩无需手动接口。验证：`uv run pytest -q` 对应用例通过。
- [x] 6.2 运行完整校验：`uv run pytest -q`、`uv run ruff check .`、`uv run mypy`、`cd web-console && npm run build`。验证：全部通过，无新增告警。
- [x] 6.3 浏览器验收（本机或远端）：首轮发送后侧栏显示 AI 标题；改名后侧栏与聊天标题更新；上下文面板只有自动压缩状态、没有手动按钮；旧会话显示回退标题。验证：截图/录屏或测试记录。

## Workflow follow-up

- Archive the change after implementation and review are complete.
- Verify the archived specs include `session-titles` and the modified `context-compression` / `workspace-management` requirements.
