# Tasks

## 1. 直接检索 API

- [x] 1.1 在 `agent-runtime/agent_runtime/knowledge/service.py` 增加 `resolve_readable_kb_ids`：按 `can_read` 校验、去重并保持顺序；在 `tests/test_knowledge_api.py` 覆盖自己的库、共享库、跨用户私有库、管理员读私有库。验证：新增用例通过。
- [x] 1.2 在 `agent-runtime/agent_runtime/knowledge/api.py` 增加 `POST /api/knowledge/search`：校验 `kb_ids`/`query`/`top_k`，复用 `retrieval.search()`，返回 `{chunks}`；覆盖成功、空结果、参数错误、embedding 503、top_k 上限、多库去重。验证：`uv run pytest -q tests/test_knowledge_api.py` 通过。
- [x] 1.3 在 `README.md` API 表与 `docs/agent-framework.md` 知识库段落补直接检索接口、权限（can_read）与 503 行为。验证：`rg 'POST /api/knowledge/search|knowledge-retrieval' README.md docs/agent-framework.md` 命中且描述与实现一致。

## 2. chat / resume 后端能力

- [x] 2.1 `framework/presets/chat.py` 与 `resume.py` 打开 `knowledge_enabled=True`、`skills_enabled=True`；把 `tests/test_knowledge_runtime.py::test_chat_rejects_knowledge_for_unsupported_agent` 改用仍不支持的 `planner`。验证：`uv run pytest -q tests/test_knowledge_runtime.py` 通过。
- [x] 2.2 新增 chat / resume 知识库测试：绑定后 system prompt 含“可检索知识库”、工具表含 `search_knowledge`；`/api/chat` 与 `/api/resume/chat` 都带 `kb_ids` 时能检索并引用；不绑定时不注入工具；跨用户绑定 400。验证：新增用例通过。
- [x] 2.3 新增 chat / resume 技能测试：绑定后 system prompt 含“可用技能”、工具表含 `load_skill`；不绑定时不注入；跨用户绑定 400；`load_skill` 只能读取已绑定技能。验证：新增用例通过。
- [x] 2.4 验证 chat / resume 的资源恢复：`GET/PATCH /api/agents/chat/chat/<sid>/resources` 与 `/api/agents/resume/chat/<sid>/resources` 能读回 `kb_ids`/`skill_ids`。验证：新增用例通过。
- [x] 2.5 `README.md` 与 `docs/agent-framework.md` 更新：聊天/简历会话可绑定知识库与技能，未选择时行为不变；说明权限（can_bind）。验证：文档描述与 2.2–2.4 的实际行为一致。

## 3. 共享选择器与 `/` 解析

- [x] 3.1 新增 `web-console/src/components/SkillPicker.vue`、`KnowledgePicker.vue`（按钮 + popover + checkbox + 管理入口），并在 `AgentChat.vue` 中替换现有内联面板。验证：`cd web-console && npm run build` 通过，`/agents` 页面技能/知识库选择与恢复行为不变。
- [x] 3.2 新增纯函数 `web-console/src/skillCommand.js` 与 `useSkillCommand.js`：识别开头 `/name`、匹配技能名、剥离前缀、未知回退、空正文提示、多选技能不受影响。验证：用 Node 脚本覆盖已知/未知/空正文/前后空白四类输入，输出符合预期。
- [x] 3.3 在 `ChatView.vue`、`ResumeView.vue` 的输入框上方接入 `/` 自动补全菜单；选中后写入会话技能选择并剥离前缀。验证：手工在浏览器输入 `/` 能看到技能列表，选择后发送的消息不含前缀且请求带 `skill_ids`。

## 4. Chat 页接入

- [x] 4.1 `web-console/src/api/agent.js`：`sendChatMessage` 支持 `{ kb_ids, skill_ids }`；`updateAgentResources` 支持同时提交 `kb_ids`/`skill_ids`；新增 `getChatResources` 复用通用资源接口。验证：`npm run build` 通过，调用处无类型/参数遗漏。
- [x] 4.2 `ChatView.vue`：加知识库/技能选择器，发送时带 `kb_ids`/`skill_ids`；`sessionId` 变化时从 `/api/agents/chat/chat/<sid>/resources` 恢复；不选时发送空数组以清除已绑定资源。验证：`npm run build` 通过；浏览器中绑定后刷新仍恢复，未绑定时与原行为一致。
- [x] 4.3 在 `README.md` 和 `web-console/README.md` 的聊天页说明中补知识库/技能多选与 `/` 触发。验证：文档中的操作步骤可在浏览器复现。

## 5. 简历页接入

- [x] 5.1 `web-console/src/api/agent.js`：`sendResumeChatMessage` 支持 `{ kb_ids, skill_ids }`。验证：`npm run build` 通过，`/api/resume/chat` 请求体含新字段。
- [x] 5.2 `ResumeView.vue`：中栏标题旁加知识库/技能选择器，发送时带 `kb_ids`/`skill_ids`（空选择发送空数组以清除绑定）；会话恢复从 `/api/agents/resume/chat/<sid>/resources` 读回；打开新简历时保留当前选择。验证：`npm run build` 通过；浏览器中简历对话可检索知识库、可使用技能。
- [x] 5.3 `README.md` 的简历工作台段落补知识库/技能与 `/` 触发说明。验证：文档步骤可在浏览器复现。

## 6. 知识库页直接检索 UI

- [x] 6.1 `web-console/src/api/knowledge.js` 增加 `searchKnowledge({ kbIds, query, topK })`。验证：`npm run build` 通过，函数参数与后端契约一致。
- [x] 6.2 `KnowledgeView.vue` 详情抽屉增加检索框、`top_k` 与结果列表（文件名/相似度/标题路径/正文），处理加载、空结果、503。验证：`npm run build` 通过；浏览器中对已有文档的库检索能返回片段，embedding 不可用时显示错误提示。
- [x] 6.3 `README.md` 知识库页说明与 `docs/agent-framework.md` 补直接检索入口。验证：文档描述与页面实际行为一致。

## 7. 集成验证

- [x] 7.1 后端回归：`uv run pytest -q tests/test_knowledge_api.py tests/test_knowledge_runtime.py tests/test_agent_framework_api.py tests/test_agent_chat.py tests/test_agent_resume.py` 通过。
- [x] 7.2 前端构建：`cd web-console && npm run build` 通过，无新增警告。
- [x] 7.3 `openspec validate add-conversational-knowledge-and-skills --strict` 通过；`git diff --check` 通过；旧服务名/旧库名扫描只剩允许清单。
- [ ] 7.4 远端 `192.168.192.14`（Ollama bge-m3）真实验证：直接检索命中、chat 绑定 KB 后 `search_knowledge` 引用、resume 绑定 KB 后检索、chat/resume 绑定技能后 `load_skill`、`/` 触发可用。
- [x] 7.5 回归确认：`/agents` 的 general/planning 行为不变；未绑定任何资源的 chat/resume 仍是普通对话/简历助手。

## Workflow follow-up

- 完成 review 后归档 `add-conversational-knowledge-and-skills`。
- 远端验证通过后，按现有部署流程重建并重启 agent-runtime / gateway；无数据库迁移。
