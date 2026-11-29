# Proposal

## Why

知识库检索目前只存在于 `/agents` 的 general / planning agent 内部；`/chat` 和 `/resume` 使用的 chat / resume agent 没有知识库和技能能力，知识库页也只有管理、没有直接检索入口。用户上传的知识库和技能，在最常用的日常对话和简历工作台里“用不上”。

## What Changes

- 新增直接向量检索 API `POST /api/knowledge/search`：接收 `kb_ids`、`query`、可选 `top_k`，按可读权限校验，返回带相似度的片段；embedding 未配置返回 503。
- 知识库详情抽屉增加检索框与结果列表（文件名、相似度、标题路径、片段正文）。
- `chat` 与 `resume` agent 打开 `knowledge_enabled` 和 `skills_enabled`；复用现有 `apply_knowledge` / `apply_skills` 与 `search_knowledge` / `load_skill`，不新增检索或技能执行模式。
- `/chat` 与 `/resume` 页面增加知识库和技能多选；发送时携带 `kb_ids` / `skill_ids`，会话恢复读取 `/api/agents/<agent>/chat/<sid>/resources`。
- 新增 `/` 技能触发：输入框开头输入 `/` 弹出可用技能，选中后加入当前会话技能选择；发送时剥离前缀并携带 `skill_ids`；未知 `/xxx` 按普通文本处理；只有 `/skill` 没有正文时提示且不发送。
- 抽取共用的 `SkillPicker` / `KnowledgePicker` / `useSkillCommand`，供 chat、resume、agents 三处复用。
- 不选知识库 / 技能时，chat 与 resume 保持原有行为。

## Capabilities

### New Capabilities

- `knowledge-retrieval`: 直接向量检索 API 与知识库页检索入口，定义可读权限、结果形状与 embedding 不可用时的行为。
- `conversational-knowledge`: chat / resume 会话绑定知识库，并通过 `search_knowledge` 检索与引用来源。
- `conversational-skills`: chat / resume 会话绑定技能，并通过 `load_skill` 使用技能；定义 `/` 触发的前端契约。

### Modified Capabilities

（无。现有知识库与 agent 能力规范都在未归档变更中；本变更新增会话面能力，不修改 `openspec/specs/` 下已有规范。）

## Impact

- 后端：`agent-runtime/agent_runtime/knowledge/api.py`、`knowledge/service.py`、`framework/presets/chat.py`、`framework/presets/resume.py`、`app.py`（复用已有 `kb_ids` / `skill_ids` 处理）。
- 前端：`web-console/src/views/ChatView.vue`、`ResumeView.vue`、`KnowledgeView.vue`、`components/AgentChat.vue`、`api/agent.js`、`api/knowledge.js`，新增共用选择器与 `/` 命令解析 composable。
- 文档：README、`docs/agent-framework.md`、`web-console/README.md`。
- 数据：无 schema 迁移；直接检索读取现有 `kb_chunks` / pgvector。
- 测试：新增直接检索、chat/resume 知识库与技能注入测试；更新现有“chat 拒绝知识库”的用例；前端构建；远端 Ollama/bge-m3 真实检索验证。
