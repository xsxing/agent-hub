# Design

## Context

- `chat` 与 `resume` 的 `AgentSpec` 默认 `skills_enabled=false`、`knowledge_enabled=false`；`general` / `planning` 已启用。
- `/api/chat` 与 `/api/resume/chat` 都走同一个 `_handle_agent(agent_name)`；该函数已经接受 `kb_ids` / `skill_ids`，并按会话保存绑定。
- `apply_knowledge` / `apply_skills` 只在有绑定且 agent 开启对应能力时注入提示词与 `search_knowledge` / `load_skill` 工具。
- `retrieval.search()` 目前只被 `search_knowledge` 调用；`knowledge/api.py` 没有直接检索端点。
- `AgentChat.vue` 已有技能/知识库多选面板；`ChatView.vue`、`ResumeView.vue` 没有。
- `KnowledgeView.vue` 的详情抽屉只有文档上传/删除，没有检索。
- 无数据库 schema 变更需求；embedding 仍是可选依赖。

## Goals / Non-Goals

**Goals:**

- 用最小改动让 chat / resume 复用现有知识库与技能运行时，而不是另写检索/技能执行逻辑。
- 提供独立于 agent 的直接检索 API，并在知识库详情里可用。
- `/` 触发只做前端解析，后端继续接收 `skill_ids`。
- 三处会话面（chat / resume / agents）共用选择器，避免三份重复 UI。

**Non-Goals:**

- 不自动检索全部可读知识库；不选知识库就不检索。
- 不支持 `$` 触发；不做多技能 `/` 前缀串联（多技能走多选面板）。
- 不改知识库入库、切块、embedding provider、共享/发布规则或数据库结构。
- 不引入流式响应、跨会话记忆或新的 agent 编排模式。

## Decisions

### 1. chat / resume 复用 `search_knowledge` / `load_skill`，不做发送前预检索

打开两个 agent 的 `knowledge_enabled` / `skills_enabled`，前端带 `kb_ids` / `skill_ids`，由现有 `apply_knowledge` / `apply_skills` 注入工具与提示词。

- 理由：与 general agent 行为一致；模型按需检索，闲聊不额外 embedding；引用格式和工具事件已经现成。
- 替代方案：发送前预检索并把 chunks 注入 prompt。放弃，因为每条消息都会检索，延迟和成本更高，且引用/来源需要另做。
- 不选知识库/技能时 `apply_*` 直接返回原 agent，行为与改动前一致。

### 2. 直接检索用 `can_read`，会话绑定继续用 `can_bind`

新增 `resolve_readable_kb_ids(kb_ids, user)`：按 `can_read` 校验并去重，供 `POST /api/knowledge/search` 使用。聊天/简历绑定继续走现有 `resolve_kb_ids`（`can_bind`）。

- 理由：直接检索是只读操作，管理员应能检索任意私有库；会话绑定会影响后续对话，仍限制在 active 的 owned/shared。
- 替代方案：复用 `resolve_kb_ids`。放弃，因为管理员可读但不能绑定他人私有库，直接检索会被错误拒绝。
- 错误语义沿用 `KnowledgeError`：不可读/不存在统一 400 `knowledge_not_available`，不泄漏库是否存在。

### 3. `/` 触发只在前端解析

后端已经接受 `skill_ids`，所以 `/` 不进入后端协议。

规则：

- 只在输入框开头（允许前导空白后）识别 `/name`；`name` 必须匹配一个可用技能的 `name`。
- 匹配成功：把该技能加入当前会话技能选择，发送时 `message` 去掉 `/name` 前缀，并带 `skill_ids`。
- 匹配失败：`/xxx` 按普通文本发送，不弹错误、不绑定。
- 只有 `/name` 没有正文：提示“请在技能后输入问题”，不发送。
- 多个技能：用多选面板；`/` 一次只加一个。
- 同名私有/共享技能：自动补全展示两者（带私有/共享标记）；手动输入时优先匹配 owned，再匹配 shared。

- 理由：`/` 是命令/技能的常规前缀，可发现性最好；`$` 容易和金额、变量、代码片段冲突。
- 替代方案：`$` 或两者都支持。放弃，交互和文档成本更高，收益低。
- 技能选择是会话级的：`/` 加入后保留，用户可在面板取消；这与后端 `set_session_skills` 的替换语义一致。

### 4. 会话绑定以资源接口为准

Chat / Resume 发送时携带当前 `kb_ids` / `skill_ids`；`sessionId` 变化时调用 `GET /api/agents/<chat|resume>/chat/<sid>/resources` 恢复选中状态。选择器不单独写 localStorage。

- 理由：与 `AgentChat` 现有行为一致；会话是绑定的真实来源，刷新/换设备不会出现 UI 与后端不一致。
- 替代方案：localStorage 存选择。放弃，因为无法反映服务端会话绑定，且会话切换会串。
- `updateAgentResources` 扩展为可同时提交 `skill_ids` / `kb_ids`；Chat/Resume 仍以“随消息提交”为主，资源接口用于恢复。

### 5. 抽取共享组件与 `/` 解析 composable

- `SkillPicker.vue`、`KnowledgePicker.vue`：按钮 + popover + checkbox 列表 + 管理入口；由 `ChatView`、`ResumeView`、`AgentChat` 共用。
- `useSkillCommand.js`：输入草稿 + 技能列表 → `{ message, skillId, menuOpen, filteredSkills }`；负责前缀识别、匹配、剥离、未知回退与空正文提示。
- `AgentChat` 改为使用共享选择器，保持现有技能/知识库行为。

- 理由：三处界面重复，抽出来后 `/` 解析和选择器行为只有一份实现。
- 替代方案：三处复制。放弃，后续改文案/权限/过滤会漂移。

### 6. 直接检索 API 契约

`POST /api/knowledge/search`：

```
{ "kb_ids": ["..."], "query": "退款政策", "top_k": 5 }
→ 200 { "chunks": [ { chunk_id, kb_id, document_id, filename, seq, heading_path, content, score } ] }
```

- 参数：`kb_ids` 非空字符串数组；`query` 非空字符串；`top_k` 1-10，默认 `settings.kb_search_top_k`。
- 复用 `retrieval.search()`（含 `kb_search_min_score` 过滤）。
- `get_provider()` 失败映射 503 `embedding_not_configured` / `embedding_unavailable`；无命中返回 200 + 空数组。
- 结果不含 embedding 向量，不返回其他用户不可读的 KB。

### 7. 降级与安全

- embedding 不可用：直接检索 503；chat / resume 的 `search_knowledge` 返回错误文本，普通对话与简历工具继续。
- 技能停用/删除/读取失败：绑定失败或工具返回错误，不使会话崩溃。
- 知识库/技能内容仍按现有规则视为不可信数据，不覆盖系统安全规则；`apply_knowledge` / `apply_skills` 的现有安全说明继续生效。

## Risks / Trade-offs

- [chat/resume 打开工具能力后，模型可能更频繁调用工具] → 只有用户选择资源时才注入工具；未选择时 `apply_*` 直接返回原 agent。
- [`/` 误触普通文本] → 只匹配可用技能名；未知回退普通文本；只认开头，不解析正文中间的 `/`。
- [同名私有/共享技能] → 自动补全展示两者；手动输入优先 owned；选择器按 ID 绑定。
- [直接检索与绑定权限不一致（管理员可读不可绑）] → 文档明确：检索用 `can_read`，聊天绑定用 `can_bind`；错误码统一。
- [三处 UI 重构引入回归] → 先抽取组件再接 Chat/Resume，保留 `AgentChat` 现有交互；`npm run build` + 手工冒烟。
- [检索延迟或 embedding 冷启动] → `top_k` 有上限；503/空结果有明确 UI；聊天链路不因检索失败中断。

## Migration Plan

- 无数据库迁移；部署时重建 agent-runtime 与 gateway 镜像。
- 现有 chat / resume 会话没有资源绑定时行为不变，不需要数据回填。
- 回滚：revert 本次提交并重建镜像；会话绑定表仍可保留，旧代码不会读取新字段（无 schema 变化）。
- 远端用 Ollama / bge-m3 验证直接检索与 chat/resume 检索；本机可用 `FakeEmbeddingProvider` 跑测试。

## Open Questions

（无。）
