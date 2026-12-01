# Design

## Context

- 自动压缩已经存在：`framework/agent.py::model_node` 记录 `usage.prompt_tokens`，`app.py::_make_prepare_hook` 在每次 `prepare_context` 时调用 `compress_context`，超过阈值会压缩、持久化摘要并写 `context_compressed` 事件；`tests/test_agent_langgraph_integration.py::test_chat_triggers_automatic_context_compression` 已覆盖自动触发。
- 但用户可见入口仍是 `ContextPanel.vue` 的「立即压缩」按钮与 `POST /api/agents/{name}/chat/{sid}/compact`，容易让人以为必须手动；用户明确要求纯自动并去掉手动按钮。
- 会话标题目前没有持久化字段：`app.py::_session_title` 取首条 user 消息做空白归一化后截断，工作区会话列表与会话元数据都临时计算；`sessions` 表没有 `title` 列。
- 首轮成功运行有两条返回路径：初始运行完成（`_handle_agent` 内 `run_store.finish` 后）与审批完成（`_decide_approval` 内完成路径）；两条都需要挂标题生成。
- 工作区会话列表/元数据的前端已显示 `title`，侧栏、聊天页、简历页与 agents 页共用 `WorkspaceSidebar.vue`；手动改名入口可以复用 `useWorkspacePanels.js` 的弹窗模式。

## Goals / Non-Goals

**Goals:**

- 压缩只保留自动路径：达到阈值后在下一次模型调用前自动压缩；移除手动 API 与前端按钮，上下文面板只展示占用、摘要与「自动压缩」状态。
- 首轮成功后生成一个可读的 AI 会话标题，持久化到会话记录；失败回退首条消息；标题不阻塞回复。
- 允许用户手动重命名；自动生成不得覆盖已有/手动标题。
- 工作区侧栏、聊天页标题与会话元数据统一展示存储标题或回退标题。

**Non-Goals:**

- 不做每轮回复后主动压缩；自动压缩仍在“下一次模型调用前”触发，不额外增加后台摘要调用。
- 不做标题定期重新生成、AI 标题多候选或独立标题模型；使用当前生效模型与小参数调用。
- 不回填历史会话标题；旧会话继续使用首条消息回退，用户可手动改名。
- 不改变 checkpoint 对标题的语义；标题是会话级字段，不随 checkpoint 回退。
- 不做标题的人工翻译、分类或标签。

## Decisions

### D1 自动压缩是唯一用户路径

- 保留现有 `prepare_context` 自动压缩与 `usage`/估算校准逻辑；删除 `POST /api/agents/{name}/chat/{sid}/compact`、`app.state.compact_context`、`_compact_context`，以及前端 `compactAgentContext`、`useConversation.compacting/compactContext`、`ContextPanel` 的「立即压缩」按钮与事件。
- `ContextPanel` 保留占用比例、阈值、摘要卡片，并增加「自动压缩」状态标识；不显示任何手动触发控件。
- 自动触发仍发生在下一次模型调用前；如果模型没有返回 `usage`，`compress_context` 仍以消息估算触发，测试需覆盖“无 usage 时自动压缩”。
- 理由：用户要求纯自动；保留手动接口会造成双路径和误解。现有自动测试证明触发链路可用，本次主要移除手动面并补强估算触发覆盖。
- 备选：保留内部 `/compact` 仅给运维/测试用 → 仍是用户可发现的手动路径，放弃；每轮回复后后台主动压缩 → 多一次摘要调用且与下一轮并发需要额外锁，用户未选择，放弃。

### D2 首轮完成后同步生成标题

- 在首轮成功运行完成、写入 assistant 消息后，调用标题生成辅助函数；使用首条 user 消息 + 助手回复（各截断）构造提示词，调用当前生效的 `gateway.chat`。
- 生成使用同一 `LLMConfig`，但以 `temperature=0.2`、`reasoning_effort=None` 的副本调用，避免高思考等级带来额外成本；`asyncio.wait_for` 施加 `AGENT_SESSION_TITLE_TIMEOUT`（默认 10 秒）。
- 仅当会话标题为空且 user 消息数为 1 时尝试；失败/超时记录日志并保留空标题，聊天响应正常返回。标题生成在响应返回前完成，因此前端发送后的 `refreshSessions()` 能直接读到新标题。
- 标题清理：空白归一化、去掉首尾引号/反引号、去掉常见 Markdown 标记与前缀（如“标题：”）、按 `AGENT_SESSION_TITLE_MAX_CHARS`（默认 30）截断；空结果视为失败。
- 理由：同步但短超时使 UI 确定、测试可脚本化（FakeGateway 的第二个响应即标题），避免后台任务与前端轮询；只在首轮多一次短调用。
- 备选：后台异步生成 → 需要前端延迟刷新或轮询，标题出现时机不确定；只用首条 user 消息 → 质量较低；独立标题模型 → 配置与成本面更大。均放弃。

### D3 标题持久化、回退与并发保护

- `sessions` 增加可空 `title` 列；`ChatSession.as_dict` 输出 `title`。迁移只加列，不回填。
- 自动写标题使用 `UPDATE sessions SET title=:title WHERE session_id=:sid AND title IS NULL`；手动改名在自动任务之前发生时，自动更新影响 0 行。
- 读取优先 `row.title`；为空时回退 `_session_title(first_user)`（空白归一化 + 80 字符），没有 user 消息时为“新会话”。旧会话无需迁移即可继续使用。
- 理由：标题是会话级展示字段，不应影响消息/事件；条件更新同时解决并发与手动优先。

### D4 手动重命名 API

- 新增 `PATCH /api/agents/{name}/chat/{session_id}/title`，体 `{title}`；复用 `_owned_session` 做所有权校验，跨用户/不存在 404。
- 标题 trim 后必须 1..80 字符；空、纯空白、超长或含换行的标题返回 400 `invalid_title`。更新 `sessions.title`，不更新 `updated_at`（避免仅改名就改变会话排序）；返回会话元数据。
- 理由：与会话级 `resources`/`model-config`/`workspace` 端点保持一致；80 字符给手动命名留空间，AI 生成默认 30。
- 备选：`PATCH /api/workspaces/{id}/sessions/{sid}` → 与现有会话端点风格不一致，放弃。

### D5 读取路径与会话列表

- `GET /api/workspaces/{id}/sessions` 的 `title` 改为 `row.title or _session_title(first_user)`；仍按 `updated_at desc` 排序，标题不参与排序。
- `GET /api/agents/{name}/chat/{sid}` 元数据从 `_owned_session` 的 `as_dict` 读 `title`，为空时回退首条 user 消息。
- 标题与工作区归属独立：移动会话不改变标题；删除工作区仍级联删除会话与标题。
- 理由：一次读取即可展示，不再需要窗口函数取首条消息作为唯一标题来源；回退查询保留以兼容旧会话。

### D6 前端展示与改名

- `ContextPanel.vue` 删除 `compacting` prop 与 `compact` emit/按钮，增加「自动压缩」状态；`ChatView`/`ResumeView`/`AgentChat` 删除 `:compacting`/`@compact`，`useConversation` 删除 `compacting` 与 `compactContext`，`api/agent.js` 删除 `compactAgentContext`。
- `WorkspaceSidebar.vue` 的会话项增加「改名」入口；与「移动」一起放在悬停动作区，窄屏/触屏常显。`useWorkspacePanels.js` 增加 rename 弹窗状态与动作，新增 `SessionRenameDialog.vue`；`stores/workspace.js` 增加 `renameSession(agent, sessionId, title)` 并更新本地会话列表。
- `ChatView.vue` 的标题从工作区 `sessions` 中当前会话读取标题（缺失时“聊天”），侧栏刷新后自动更新；`AgentChat.vue`/简历页继续由侧栏展示标题，避免再引入重复标题控件。
- 标题按纯文本插值渲染，不使用 `v-html`；长标题由 CSS 省略。
- 理由：复用现有工作区弹窗/侧栏模式，三页一致；不新增轮询或后台任务。

### D7 配置与失败降级

- 新增 `AGENT_SESSION_TITLE_ENABLED`（默认 true）、`AGENT_SESSION_TITLE_MAX_CHARS`（默认 30）、`AGENT_SESSION_TITLE_TIMEOUT`（默认 10 秒）；关闭时不调用标题模型，回退与手动改名仍可用。
- 标题生成/超时/解析失败全部捕获并记录日志，不改变 run 结果、不返回 5xx；压缩失败仍走既有 `compress_context` 降级。
- 理由：标题是增强信息，不能影响主对话；可关闭以控制成本。

### D8 迁移与兼容

- Alembic 新 revision：`sessions` 增加 `title TEXT NULL`，`down_revision` 为当前 head `f1a2b3c4d5e6`；降级删除该列。
- `/compact` 删除是 **BREAKING**：前端与文档同步移除；内部 `compress_context` 服务保留给自动路径。`GET /context` 继续返回占用/摘要。
- 旧会话标题为空，读取回退；无需数据回填。标题生成只影响首轮新会话。
- 回滚：回滚应用与 Alembic（drop `title`）；手动压缩接口如需恢复可从上一版本恢复，不在本变更内保留开关。

## Risks / Trade-offs

- [首轮多一次标题 LLM 调用、增加少量延迟] → 短超时、低温度、无思考等级、可配置关闭；仅首轮且标题为空时调用。
- [标题生成与手动改名并发] → `WHERE title IS NULL` 条件更新；手动标题优先。
- [标题质量/语言不稳定] → 中文提示词要求使用对话主要语言、去除 Markdown/引号；30 字符上限；用户可手动改名。
- [删除 `/compact` 破坏旧客户端/测试] → 明确 BREAKING，更新 README/前端/测试；内部自动路径不受影响。
- [自动压缩仍需下一次调用才发生] → 上下文面板标注「自动压缩」，保留占用/摘要；不增加后台压缩调用，避免并发与成本。
- [FakeGateway 脚本顺序被标题调用打乱] → 标题调用放在主 run 完成之后，脚本按“主回复 → 标题”顺序编写；集成测试用真实顺序断言。
- [标题生成改变现有测试的网关调用次数/脚本] → 共享测试 fixture 默认设 `AGENT_SESSION_TITLE_ENABLED=false`，仅在标题专属测试显式启用；修正依赖调用次数的断言。
- [旧会话无标题] → 回退首条消息，不迁移；用户可手动改名。
- [标题超长/含换行破坏布局] → 生成侧清洗与截断，前端 CSS 省略，纯文本渲染。

## Migration Plan

1. 备份数据库；运行 Alembic 升级（`sessions.title` 可空列）。
2. 部署后端与前端；重启 agent-runtime（标题生成与 `/title` 路由）和 gateway（UI）。
3. 验证：首轮聊天生成标题、列表/元数据返回标题、手动改名、刷新后保持；自动压缩仍触发且 UI 无手动按钮；旧会话回退正常。
4. 回滚：回滚应用；Alembic 降级删除 `title` 列。`/compact` 的恢复不在本变更范围内。

## Open Questions

（无。自动压缩时机、标题生成时机、手动改名范围均已确定。）
