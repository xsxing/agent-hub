# Tasks

## 1. 后端会话引用模块与配置

- [x] 1.1 `agent-runtime/agent_runtime/framework/config.py` 增加 `session_ref_max_sessions`（默认 3）、`session_ref_max_messages`（默认 12）、`session_ref_max_chars`（默认 4000）、`session_ref_total_chars`（默认 8000）及 `AGENT_SESSION_REF_*` 环境变量解析；`docs/operations.md` 登记。补 `tests/test_agent_framework_config.py` 默认值/环境变量/非法值。验证：`uv run pytest -q tests/test_agent_framework_config.py` 通过。
- [x] 1.2 新增 `agent-runtime/agent_runtime/session_refs.py`：`SessionReferenceError`、`SessionReference`、`resolve_session_references`（同用户/同工作区/非当前会话、去重、数量/消息数/字符预算、标题回退）与 `render_session_references`（`<referenced_sessions>` 数据块、转义闭合标签）。新增 `tests/test_agent_session_refs.py` 覆盖有效引用、跨工作区/跨用户、当前会话、引用数量超限、消息/字符预算截断、渲染转义。验证：`uv run pytest -q tests/test_agent_session_refs.py` 通过。

## 2. 后端请求、持久化与历史

- [x] 2.1 `models.py` 的 `Message` 增加可空 JSONB `session_refs`；新增 Alembic 迁移（可空、不回填、支持 downgrade）；`history.py` 的 `append_message` 接受 `session_refs`，`as_dict`/`list_messages` 返回；历史接口返回该字段。更新 `tests/test_agent_history.py`。验证：`uv run pytest -q tests/test_agent_history.py` 通过。
- [x] 2.2 `app.py` 的 `ChatBody` 增加 `session_refs`；`_run_agent_turn` 在创建 run 前解析引用（400 `invalid_session_ref`），从模型消息剥离 `@session:<id>`，追加文件/会话引用块，并把 `[{session_id,title}]` 快照写入用户消息。补 `tests/test_agent_framework_api.py`：有效注入、跨工作区/当前会话/引用数量超限 400、长会话截断、历史返回快照、模型消息不含标记、无引用不回归。验证：`uv run pytest -q tests/test_agent_framework_api.py tests/test_agent_session_refs.py` 通过。

## 3. 前端 @ 选择器与会话 token

- [x] 3.1 `web-console/src/fileMention.js`：文件扫描排除 `session:` 前缀；新增 `scanSessionMentions` / `extractSessionRefs`；`splitMentionSegments` 返回会话片段（或提供独立拆分函数）。新增/更新纯函数测试覆盖 `@session:<id>` 与 `@file` 共存、去重、未知标记。验证：`cd web-console && node --test src/fileMention.test.js`（或对应测试）通过。
- [x] 3.2 `useFileMention.js` 增加 `selectSession(session)`（插入 `@session:<id> `、恢复光标）；`FileReferencePicker.vue` 增加「文件 / 会话」切换、当前工作区会话列表（排除当前会话）、按标题/agent 过滤、`select-session` 事件；更新 `FileReferencePicker.spec.js`。验证：`cd web-console && npx vitest run src/components/FileReferencePicker.spec.js` 通过。

## 4. 前端消息渲染与发送

- [x] 4.1 `UserMessageText.vue` 增加 `sessionRefs` prop，先扫技能/会话 token 再处理 `@file`，会话 chip 显示「会话：标题」；`MessageBubble.vue` 透传 `sessionRefs`；`useConversation.js` 的 `mapHistory`/`sendUserMessage` 支持 `sessionRefs` 快照。更新 `UserMessageText.spec.js`、`useConversation.stream.spec.js`。验证：`cd web-console && npx vitest run src/components/UserMessageText.spec.js src/composables/useConversation.stream.spec.js` 通过。
- [x] 4.2 `AgentChat.vue` / `ResumeView.vue`：`buildMessageExtra` 携带 `session_refs`，发送时传 `sessionRefs` 快照；选择器传入 `store.sessions` 与当前 `sessionId`，处理 `select-session`。验证：`cd web-console && npm run build` 无警告。

## 5. 集成验证与文档

- [x] 5.1 全量后端 `uv run pytest -q`、前端 `cd web-console && npm test && npm run build`；真实栈：在简历对话中通过 `@` 选择聊天会话，消息显示会话 chip，模型回答能引用其内容；刷新后 chip 恢复；跨工作区/当前会话被拒绝；文件引用与技能触发不受影响。更新 `README.md` 说明 `@` 可引用文件或会话，并把验收结果补记到 `design.md`。验证：命令全绿并记录结果。

## Workflow follow-up

- 连同 `isolate-agent-sessions` 一起归档并同步主 specs。
