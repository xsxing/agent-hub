# Tasks

## 1. 前端粘贴与预创建会话

- [x] 1.1 `web-console/src/api/agent.js` 增加 `createAgentSession(agent, workspaceId)`（`POST /api/agents/<name>/chat/sessions`）；`useConversation` 增加 `adoptSession(sessionId)`；验证：API/组件测试断言预创建后当前会话 id 被采用。
- [x] 1.2 新增 `web-console/src/composables/usePasteAttachment.js`：仅处理 `text/plain`，阈值默认 1,000 字符或 20 行；超过 64 KiB 返回可读错误；无会话时先预创建；Markdown 风格判定、`pasted/<session_id>/粘贴的 Markdown (n).md` / `.txt` 命名递增；上传携带 `session_id`；验证：新增 `usePasteAttachment.spec.js` 覆盖大文本、短文本、超限、上传失败、命名递增、预创建失败。
- [x] 1.3 在 `AgentChat.vue` 的 textarea 接入 `@paste`，上传期间显示 pending 并禁用发送；成功后通过 `insertMention` 插入 `@pasted/<session_id>/...`；验证：组件测试断言发送请求的 `file_refs` 包含该路径，草稿不含原文。
- [x] 1.4 在 `ResumeView.vue` 接入同一 composable；验证：简历页组件测试与手测行为一致。

## 2. 附件卡片、预览与文件浏览

- [x] 2.1 扩展 `UserMessageText.vue`：`@pasted/...` 渲染为附件卡片（文档图标、显示名、类型），普通 `@path` 仍为文件 chip，`@session` 与 `/skill` 不变；点击 emit `open-file`；验证：`UserMessageText.spec.js` 覆盖四类片段。
- [x] 2.2 新增 `FilePreviewDrawer.vue`：按 `workspaceId` + `sessionId` + `path` 调用带 `session_id` 的 `downloadWorkspaceFile`，展示加载中、文件缺失、读取失败；提供复制、下载、关闭/Escape；验证：组件测试覆盖成功、404、失败。
- [x] 2.3 在 `MessageBubble.vue` 转发 `open-file`，`AgentChat.vue` / `ResumeView.vue` 挂载抽屉并管理 `{open, path, title, sessionId}`；验证：点击卡片打开对应附件的组件测试通过。
- [x] 2.4 `FileReferencePicker.vue` 过滤 `pasted/`；`WorkspaceFilesDrawer.vue` 默认隐藏 `pasted/`，增加携带当前 `session_id` 的「粘贴附件」入口；验证：组件测试断言选择器/普通列表不出现 `pasted/`，入口只显示当前会话附件。

## 3. 后端会话作用域与文件 API

- [x] 3.1 新增 `POST /api/agents/<name>/chat/sessions`：校验 agent/工作区归属，创建空会话并返回 `{session_id, workspace_id, agent}`，不创建消息/运行；验证：后端测试覆盖默认工作区、指定工作区、越权 404、未知 agent 404。
- [x] 3.2 聊天端点校验 `file_refs`：`pasted/` 路径必须以 `pasted/<当前 session_id>/` 开头，否则 400 `invalid_file_ref` 且不创建运行；验证：后端测试覆盖当前会话、其他会话、普通文件引用。
- [x] 3.3 工作区文件列表/下载/删除对 `pasted/` 要求 `session_id` 且路径前缀匹配；普通根目录列表隐藏 `pasted/`；上传到 `pasted/` 要求 `session_id`、前缀匹配、禁止覆盖；验证：后端测试覆盖本会话列表、跨会话 404、普通列表隐藏、上传冲突。
- [x] 3.4 会话移动时复制旧工作区 `pasted/<session_id>/` 到目标工作区；复制失败整体回滚；无附件移动行为不变；验证：后端测试覆盖成功、复制失败回滚、无附件。
- [x] 3.5 增加空会话与孤儿 `pasted/` 目录的清理策略（脚本/运维文档）；验证：清理脚本测试或文档命令可执行。

## 4. 文档与测试

- [x] 4.1 更新 `docs/agent-framework.md` 与 `docs/api-reference.md`：预创建会话端点、`pasted/<session_id>/` 规则、文件 API 的 `session_id`、带附件移动复制；验证：文档检索到对应说明。
- [x] 4.2 运行前端/后端测试与构建；验证：`cd web-console && npm test`、`npm run build`、`uv run pytest`、`mypy`/`ruff`/pre-commit 通过。

## 5. 浏览器端到端验证

- [x] 5.1 在 `/agents/chat` 粘贴 ≥ 1,000 字符文本并发送；验证：消息显示附件卡片，点击打开抽屉显示原文，复制/下载可用，模型引用附件内容；首次粘贴时预创建会话成功。
- [x] 5.2 刷新页面并重新打开会话；验证：附件卡片仍在，点击仍能预览。
- [x] 5.3 同一工作区新建另一个会话：`@` 选择器、默认文件浏览都看不到前一个会话的附件；直接请求 `pasted/<其他 sid>/...` 返回 400/404。
- [x] 5.4 边界验证：短文本内联；超过 64 KiB 报错；普通 `@` 文件/会话 chip 与 `/skill` 不变；`/resume` 行为一致；带附件会话移动后附件仍可预览。
- [x] 5.5 清理测试产生的 `pasted/` 目录、空会话、测试用户；验证：工作区文件、会话与容器无残留，服务 healthy。

## 6. 内容标题与隐藏内部路径

- [x] 6.1 `usePasteAttachment` 从内容提取标题（首个 Markdown 标题或首行有效文本，截断，回退“文档”），清洗文件名并处理同名 ` (2)`、` (3)`；验证：`usePasteAttachment.spec.js` 通过。
- [x] 6.2 `UserMessageText` 附件卡片显示内容标题，`FilePreviewDrawer` 只显示“本会话附件”，不显示 `pasted/` 路径或会话 id；验证：`UserMessageText.spec.js`、`FilePreviewDrawer.spec.js` 通过。
- [x] 6.3 前端测试与构建；验证：`cd web-console && npm test`（248 passed）、`npm run build` 成功，并在浏览器复验卡片标题与抽屉。

## 7. 输入框不再暴露内部路径

- [x] 7.1 `usePasteAttachment` 改为维护 `{path,title}` 附件列表，不再把 `@path` 插入草稿；提供移除/清空与 `buildDisplayMessage`；验证：`usePasteAttachment.spec.js` 通过。
- [x] 7.2 新增 `ComposerAttachments` 并在 `AgentChat` / `ResumeView` 输入框上方展示；发送时合并附件路径到 `file_refs`、构造含 `@path` 的 `display_message`，只有附件也可发送；验证：`ResumeView.spec.js` 通过，输入框不含 `pasted/`。
- [x] 7.3 前端构建与浏览器复验；验证：输入框为空、附件 chip 显示内容标题、发送后附件卡片正常、页面文本不含 `pasted/` 或 session id。

## 8. 无空会话与清理

- [x] 8.1 后端支持 `draft_session_id`：`create_session` 可指定 id；首次发送用草稿 id 建会话；`pasted/<draft_uuid>/` 在会话创建前允许上传/列举/下载；非法 id 返回 400；验证：`tests/test_paste_attachments.py::test_draft_session_id_defers_session_creation` 通过。
- [x] 8.2 前端 `usePasteAttachment` 生成/复用草稿 session id，不再调用预创建接口；`buildChatBody` 携带 `draft_session_id`；验证：`usePasteAttachment.spec.js`、`ResumeView.spec.js` 通过。
- [x] 8.3 侧栏隐藏没有消息且非当前的会话，当前空会话保留；验证：`WorkspaceSidebar.spec.js` 通过，浏览器粘贴前侧栏无新空会话。
- [x] 8.4 清理任务覆盖空会话与无对应会话的 `pasted/` 草稿目录；保留期后删除；验证：`test_cleanup_removes_orphan_pasted_dirs`、`test_purge_empty_sessions` 通过。
