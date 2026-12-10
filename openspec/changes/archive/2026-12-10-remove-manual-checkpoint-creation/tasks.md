# Tasks

## 1. 后端：阶段元数据与创建辅助

- [x] 1.1 为 `_create_checkpoint` 增加 `stage` 参数并写入 `state["stage"]`，在 `checkpoints/api.py` 的 `_public` 中返回 `stage`；历史无 stage 的 checkpoint 返回空值；验证：新增/更新 `tests/test_agent_checkpoints_store.py` 覆盖 stage 持久化与列表返回
- [x] 1.2 新增轮内创建辅助：使用 `app.state.sessionmaker()` 独立会话调用 `_create_checkpoint`，失败只记录 warning、不阻断运行；验证：单元测试断言创建失败不影响主流程

## 2. 后端：轮内自动创建时机

- [x] 2.1 工具调用后：在 `_run_agent_turn` 的事件 sink 中，`tool_result` 事件写入后创建 `stage="tool_result"`、标签含工具名的 checkpoint；验证：工具轮集成测试产生对应 checkpoint
- [x] 2.2 压缩前：在 `_make_prepare_hook` 中，`stats.compressed` 为真后、`save_summary` 与 `context_compressed` 事件之前创建 `stage="before_compression"` 的 checkpoint；验证：压缩集成测试产生对应 checkpoint，且快照不含新摘要
- [x] 2.3 审批中断前：在 `AgentInterrupted` 处理中、写入审批事件之前创建 `stage="before_approval"` 的 checkpoint；验证：审批测试产生对应 checkpoint，且审批行在 checkpoint 之后
- [x] 2.4 轮末：现有自动创建调用补上 `stage="turn_end"` 与可读标签；验证：成功运行测试产生轮末 checkpoint

## 3. 后端：移除手动创建与回退测试

- [x] 3.1 删除 `checkpoints/api.py` 的 `POST ""` 路由与 `CreateCheckpointBody`，删除 `app.py` 的 `_create_manual_checkpoint` 与 `app.state.create_manual_checkpoint`；验证：`rg "CreateCheckpointBody|create_manual_checkpoint" agent-runtime/agent_runtime` 无匹配
- [x] 3.2 更新 `tests/test_agent_langgraph_integration.py`：手动创建用例改为自动 checkpoint 列表 + 回退，并断言 `POST .../checkpoints` 返回 405；验证：`uv run pytest tests/test_agent_langgraph_integration.py -q` 通过
- [x] 3.3 新增轮内 checkpoint 集成测试：工具后/压缩前/审批前均出现在列表；回退到工具后 checkpoint 后消息与事件被截断、run 记录保留、下一次运行使用新 thread；验证：相关测试通过

## 4. 前端：移除手动创建并展示阶段

- [x] 4.1 `CheckpointPanel.vue` 删除标签输入框、「创建检查点」按钮、`creating` prop、`label` 状态、`onCreate` 与 `create` 事件；列表展示阶段标签/自动或历史手动类型、时间与回退；空状态文案更新；验证：`rg "创建检查点|onCreate|creating" web-console/src/components/CheckpointPanel.vue` 无匹配
- [x] 4.2 删除 `useConversation.createCheckpoint`、`checkpointCreating` 状态与导出、`api/agent.js` 的 `createCheckpoint`；`normalizeCheckpoints` 读取并保留 `stage`；移除 `AgentChat.vue`、`ResumeView.vue` 的 `checkpointCreating`/`createCheckpoint` 解构、`:creating`/`@create` 绑定；验证：`rg "createCheckpoint|checkpointCreating" web-console/src` 无匹配
- [x] 4.3 新增/更新 `CheckpointPanel.spec.js` 与 composable 测试：无创建按钮/输入框；阶段标签与自动 checkpoint 列表、回退仍可用；验证：`cd web-console && npx vitest run src/components/CheckpointPanel.spec.js src/composables/useConversation.spec.js` 通过

## 5. 文档与规范 Purpose

- [x] 5.1 更新 `docs/api-reference.md`：checkpoint 行只保留 GET 列表与 POST 回退，并说明列表返回 `stage`；更新 `docs/agent-framework.md` 为“轮内关键步骤 + 轮末自动创建、支持回退”；验证：文档不再描述手动创建
- [x] 5.2 直接更新主规范 `openspec/specs/conversation-checkpoints/spec.md` 的 Purpose，改为“自动创建轮内/轮末快照与回退”；验证：Purpose 不再声称支持手动标记

## 6. 集成验证

- [x] 6.1 运行 `uv run pytest tests/test_agent_langgraph_integration.py tests/test_agent_checkpoints_store.py tests/test_agent_checkpoint_fork.py tests/test_context_compression.py -q`、`cd web-console && npm test` 与 `npm run build`，确认全部通过
- [x] 6.2 在 `/agents/chat` 与 `/resume` 观察：检查点面板无创建入口；带工具的一轮运行在工具后产生 checkpoint；压缩/审批场景产生对应阶段；回退到轮内 checkpoint 后可继续对话

## 7. 前端：检查点内联到对话流

- [x] 7.1 `mapHistory` 保留消息 `id`；运行 completed 后重新拉取历史，使本轮乐观消息获得 id；验证：composable 测试断言消息 id 与 completed 后重载
- [x] 7.2 按 `message_id` 分组渲染检查点：用户消息后展示轮内检查点、assistant 消息后展示轮末检查点，同一消息多个检查点合并为可展开标记；未匹配的放到对话末尾；移除对话顶部的独立检查点面板，工具栏按钮只切换内联标记显示；审批卡片保持在 chat-list 内暂停消息之后、工具状态与建议动作之前；验证：组件测试覆盖分组、展开、回退、空状态以及审批卡片位于消息流内
- [x] 7.3 运行 `cd web-console && npm test` 与 `npm run build`；在 `/resume` 实际触发审批后确认「审批前」标记出现在用户消息之后、「本轮结束」在 assistant 消息之后，审批卡片位于暂停消息之后

## 8. 审批结果回显

- [x] 8.1 在 `_decide_approval` 决策成功后、恢复运行前追加 `role="tool"` 的审批结果消息「审批 <工具>：已批准/已拒绝（原因：…）」；checkpoint 标签改为「工具 <name>」「审批 <tool>」「上下文压缩」「本轮结束」；验证：审批集成测试断言消息顺序为 user → tool 审批结果 → assistant，且拒绝原因可见
- [x] 8.2 前端 `mapHistory` 识别 `tool` 角色并在对话流中渲染审批结果提示（不当作 user/assistant 气泡）；检查点列表不再展示「工具后/审批前」阶段后缀，折叠摘要直接使用「工具 list_resumes / 审批 save_resume」等可读标签；验证：composable 与 CheckpointPanel 测试覆盖 tool 映射、标签摘要与展开
- [x] 8.3 运行 `uv run pytest tests/test_agent_langgraph_integration.py -q`、`cd web-console && npm test` 与 `npm run build`；在 `/resume` 实际批准/拒绝后确认结果提示立即出现，刷新后仍存在

## 9. 检查点按类别分行

- [x] 9.1 `CheckpointPanel` 在同一消息分组内按类别分行：`工具 · <工具名列表>`、`审批 · <工具名列表>`、`上下文压缩`、`本轮结束`；每行独立展开/收起与回退，不把工具和审批合并成一行；验证：组件测试断言工具+审批分组渲染为两行
- [x] 9.2 运行 `cd web-console && npm test` 与 `npm run build`；在 `/resume` 触发包含工具与审批的一轮，确认工具行与审批行分别展示

## 10. 工具/审批改为步骤时间线

- [x] 10.1 新增 `ActionStep` 组件与匹配辅助：工具步骤显示「工具 · <工具名>」，审批结果消息解析为「审批 · <工具> · 已批准/已拒绝（原因）」；每步提供 `⋯` 菜单「回退到此前」，审批步骤匹配同工具且时间不晚于该消息的 `before_approval` checkpoint；验证：组件与辅助函数测试
- [x] 10.2 在 `AgentChat`/`ResumeView` 中用步骤行替换工具 checkpoint 行和 `tool-note`；按 `message_id` 渲染工具步骤，审批结果消息渲染为审批步骤，未匹配的步骤放在末尾；pending `ApprovalCard` 保持内联；验证：页面顺序测试/手动检查
- [x] 10.3 检查点列表移到右侧历史抽屉：工具栏「检查点」按钮打开抽屉，展示全部 checkpoint 与回退；对话流内不再渲染独立 checkpoint 行；验证：抽屉打开/关闭、回退仍可用
- [x] 10.4 运行 `cd web-console && npm test` 与 `npm run build`；在 `/resume` 实际触发工具+审批，确认显示「工具 · …」「审批 · … · 已批准」两步，回退在步骤菜单中

## Workflow follow-up

- 实现完成后归档该变更并验证归档结果。
