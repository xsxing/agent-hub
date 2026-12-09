# Tasks

## 1. 技能标记解析与消息展示

- [x] 1.1 `web-console/src/skillCommand.js`：把「仅开头单个 `/name`」改为「任意位置、可多个」的技能标记解析——token 前必须是开头或空白、名称精确匹配可用技能；返回全部命中技能与剥离后的正文；未知 `/xxx` 原样保留；自动补全菜单识别末尾 `/query` token，`selectSkill` 只替换该 token。新增 `web-console/src/skillCommand.test.js` 覆盖开头/中间/末尾、多个、未知斜杠、只有技能无正文、菜单查询与替换。验证：`cd web-console && node --test src/skillCommand.test.js` 通过。
- [x] 1.2 `web-console/src/components/UserMessageText.vue`：把用户消息文本切分为普通文本 / `@file` / `/skill` 三类片段，任意位置命中可用技能的 `/skill-name` 渲染为技能 chip；更新 `UserMessageText.spec.js` 覆盖开头、中间、末尾、多个、未知斜杠、刷新后一致。验证：`cd web-console && npx vitest run src/components/UserMessageText.spec.js` 通过。
- [x] 1.3 `agent-runtime/agent_runtime/app.py` 的 `_strip_skill_invocation`：从仅剥离开头改为剥离消息中任意位置、命中当前回合已绑定技能名的 `/skill-name` 标记，保留未知斜杠与周围正文；更新 `tests/test_agent_framework_api.py` 的剥离测试（开头/中间/末尾/多个/未知）。验证：`uv run pytest -q tests/test_agent_framework_api.py -k strip_skill` 通过。

## 2. 每轮技能快照持久化与历史接口

- [x] 2.1 后端持久化：`agent_runtime/models.py` 的 `Message` 增加可空 JSONB `skills` 字段（快照为 `[{id, name, title}]`）；新增 Alembic 迁移（可空、不回填、支持 downgrade）；`history.py` 的 `append_message` 接受可选 `skills`，`list_messages`/`as_dict` 返回该字段；`app.py` 的历史接口返回 `skills`。新增/更新 `tests/test_agent_history.py` 与历史接口用例：写入快照、读取快照、旧消息无快照仍正常返回。验证：`uv run pytest -q tests/test_agent_history.py tests/test_agent_framework_api.py` 通过。
- [x] 2.2 本轮写入：`app.py` 的 `_run_agent_turn` 在写入用户消息时，把本轮 `resolve_skill_ids` 后的 `bound_skills` 映射为 `[{id, name, title}]` 快照写入 `messages.skills`；历史消息送入模型前用本轮绑定技能名剥离任意位置的技能标记。补充端点测试：首轮绑定技能后用户消息带快照、模型输入不含斜杠、未绑定技能时快照为空。验证：`uv run pytest -q tests/test_agent_framework_api.py tests/test_agent_history.py` 通过。

## 3. 每轮标识与顶部条移除

- [x] 3.1 新增 `web-console/src/turnSkills.js` 纯函数 `resolveTurnSkills(displayText, skills)`：从用户消息文本中找出命中快照技能名的显式调用；有则返回这些技能，否则返回完整快照；空快照返回空数组。新增 `web-console/src/turnSkills.test.js` 覆盖显式优先、快照兜底、多技能、无技能、旧消息 `null`、中间/末尾调用。验证：`cd web-console && node --test src/turnSkills.test.js` 通过。
- [x] 3.2 `web-console/src/composables/useConversation.js`：`mapHistory` 映射用户消息的 `skills`，并用 `resolveTurnSkills` 给紧随其后的 assistant 消息附加 `turnSkills`；`sendUserMessage` 接受本轮快照，写入乐观 user 消息并给 assistant 占位消息计算 `turnSkills`；流式/同步路径一致。补充/更新 `useConversation.stream.spec.js`：实时发送带技能、历史恢复带技能、无技能为空。验证：`cd web-console && npx vitest run src/composables/useConversation.stream.spec.js` 通过。
- [x] 3.3 `web-console/src/components/LoadedSkills.vue` 增加紧凑变体（或新增 `TurnSkills.vue`），`MessageBubble.vue` 增加 `turnSkills` prop 并在 assistant 的 `ThinkingBlock`/正文之上渲染；删除 `AgentChat.vue` 与 `ResumeView.vue` 顶部的 `<LoadedSkills>`；补充/更新组件测试（紧凑标识、空快照不渲染、多个技能）。验证：`cd web-console && npx vitest run src/components/LoadedSkills.spec.js src/components/MessageBubble.spec.js && npm run build` 通过。
- [x] 3.4 `AgentChat.vue` / `ResumeView.vue`：手工发送、`/` 技能发送与建议动作点击都携带当前 `selectedSkills` 快照；确认移除顶部条后布局正常、每轮标识出现在回答前。验证：`cd web-console && npm run build` 无警告，并按 4.1 的真实栈场景手工验收。

## 4. 集成验证与文档

- [x] 4.1 全量后端 `uv run pytest -q`、前端 `cd web-console && npm test && npm run build`；真实栈验收：多轮 A/B 技能（`/skill` 分别放在开头、中间、末尾）、一条消息多个技能、刷新后按轮恢复、无技能轮次不显示、顶部全局条已移除；更新 `README.md` 的对话说明与 `docs/images/app-chat.png` 效果图（回答前显示每轮技能，不再有顶部条）。验证：命令全绿并把验收结果补记到 `design.md` 的实施后验证段。

## Workflow follow-up

- 评审通过后归档本 change 并同步主 specs。
