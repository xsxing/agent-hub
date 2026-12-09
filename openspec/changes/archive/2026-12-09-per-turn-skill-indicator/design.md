# Design

## Context

- 现有「已加载技能」是 `LoadedSkills.vue` 渲染的会话级顶部条，由 `AgentChat.vue` / `ResumeView.vue` 的 `selectedSkills`（当前 `selectedSkillIds` 过滤）驱动，只反映此刻绑定，不区分每条回答用了什么。
- `/skill-name` 目前只识别消息开头：前端 `skillCommand.js` 的 `COMMAND_PATTERN` 是 `^...`，`UserMessageText.vue` 也只处理前导技能；后端 `_strip_skill_invocation` 同样只剥离开头标记。用户在消息中间/末尾写技能时不会绑定、不会显示 chip，也不会从模型输入剥离。
- `messages` 表只有 `role/content/reasoning/created_at`；历史接口只返回这些字段。助手消息没有「本轮使用了哪些技能」的记录，用户消息仅靠原始 `/skill` 文本表达。
- 每轮请求的 `skill_ids` 由前端当前选择决定，后端 `resolve_skill_ids` 后写入会话绑定；`bound_skills` 在本轮运行期间可用，但运行结束后只剩会话级绑定，无法还原历史轮次。
- 旧消息没有按轮快照，无法事后推断当时的绑定；本变更不尝试回填。

## Goals / Non-Goals

**Goals:**

- 每条 assistant 回答前显示该轮技能，多轮 A/B 互不覆盖；刷新历史后仍按轮恢复。
- 用户消息中的 `/skill-name` 在任意位置、可多个地识别、展示与从模型输入剥离。
- 显式调用优先、无显式调用时回退到该轮绑定快照；没有技能不占空间。
- 顶部会话级「已加载技能」条移除，技能选择仍由工具栏 `技能 (N)` 面板承担。

**Non-Goals:**

- 不改变技能绑定、权限、`load_skill` 可见范围或技能提示词注入逻辑。
- 不回填旧消息的技能快照；旧回答前不显示每轮标识。
- 不追踪模型实际调用 `load_skill` 的动态结果；每轮标识表达的是该轮绑定/显式调用的技能，而不是模型内部加载了哪几个技能正文。
- 不新增跨消息的技能统计或分析视图。

## Decisions

### D1：每轮技能快照存在用户消息上

`messages` 表新增可空 JSONB 字段 `skills`，用户消息保存本轮发送时后端解析后的技能快照：`[{id, name, title}]`。只存用户消息；assistant 消息的每轮标识由前一条 user 消息的快照派生，不重复落库。

理由：历史展示需要「当时」的绑定，而 `session_skills` 会被后续轮次修改；只存 id 会在技能改名/删除后丢失可读信息，因此存名称与标题快照。备选方案是单独建 `message_skills` 表，查询与迁移更重，当前规模不需要。

### D2：显式调用优先，快照兜底

回答前的技能标识按以下规则计算：

1. 取该轮 user 消息的 display 文本，查找所有命中快照中技能名的 `/skill-name` 标记；
2. 若有命中，只显示这些显式调用的技能；
3. 若没有命中，显示该轮快照中的全部技能；
4. 快照为空且没有显式调用 → 不渲染。

理由：用户说「这次用 A、下次用 B」时，显式调用最贴近其意图；通过技能面板绑定但不写斜杠时，快照仍能说明本轮可用技能。快照始终保存全量，规则只在展示层做取舍，不丢失信息。

### D3：`/skill-name` 支持任意位置、多个，并统一识别规则

前端 `skillCommand.js` 从「整条消息开头的单个命令」改为「扫描整条消息的 slash token」：

- 只把 `/` 后紧跟的、精确匹配一个可用技能 `name`（小写 kebab-case）的 token 视为技能调用；
- token 前必须是字符串开头或空白，避免把 URL/路径误判；未知 `/xxx` 原样保留；
- 一条消息可以命中多个技能，全部加入会话选择，全部从模型消息中剥离；
- `needsText` 仍只在消息剥离后没有任何正文时触发。

自动补全菜单从「整段输入只有 `/query`」扩展为「光标前的最后一个 token 是 `/query`」（正则可写成 `(?:^|\s)\/([^\s]*)$`）；`selectSkill` 只替换这个尾部 token，保留前面的文本。

用户消息渲染把文本切成「普通文本 / `@file` / `/skill`」三类 segment，技能 chip 可出现在任意位置；未知斜杠保持文本。后端 `_strip_skill_invocation` 用当前回合的已绑定技能名集合，剥离消息中任意位置命中技能的 `/name` 标记，未知斜杠原样保留。

理由：用户明确指出技能不一定在开头；如果只在展示层改，模型仍会收到斜杠命令、历史消息也会把 `/xxx` 当普通指令，行为不一致。

### D4：移除顶部全局条，改为回答内紧凑标识

删除 `AgentChat.vue` / `ResumeView.vue` 顶部的 `<LoadedSkills>`；把 `LoadedSkills.vue` 改造成可复用的紧凑标识（增加 `compact` 或类似变体），在 `MessageBubble.vue` 的 assistant 分支中渲染在 `ThinkingBlock` 与正文之上。`MessageBubble` 新增 `turnSkills` prop；`AgentChat` / `ResumeView` 从消息对象传入。

理由：回答内的标识天然属于该轮，滚动历史时不会与当前绑定混淆；工具栏 `技能 (N)` 仍负责当前会话选择。

### D5：实时发送与历史恢复共用同一份派生逻辑

- 发送时：`AgentChat` / `ResumeView` 把当前 `selectedSkills` 映射为快照（`id/name/title`），传给 `sendUserMessage`；`useConversation` 把它写到乐观插入的 user 消息，并据此给紧随其后的 assistant 占位消息计算 `turnSkills`。
- 历史时：`GET /api/agents/{name}/chat/{session_id}/messages` 返回 user 消息的 `skills`；`mapHistory` 映射后用同一个纯函数计算每条 assistant 消息的 `turnSkills`。
- 纯函数（例如 `resolveTurnSkills(displayText, skills)`）只依赖 user 消息文本与快照，前后端都不需要额外的按轮接口；旧消息无 `skills` 时返回空数组。

理由：实时与历史走同一规则，避免刷新后标识变化；后端持久化的快照与前端发送时快照一致（后端以 `resolve_skill_ids` 的结果写入，前端以当前选中技能写入；请求失败时该轮不产生历史）。

### D6：数据迁移与兼容

Alembic 新增 `messages.skills` 可空 JSONB，不回填；读取时缺省为 `null` → 前端视为空快照。回滚只删除该列。历史接口新增可选字段，旧客户端忽略之；现有用户消息 chip、技能绑定与 `load_skill` 行为不变。

## Risks / Trade-offs

- 旧消息没有快照，回答前不显示技能标识 → 在 spec 中明确；用户消息里的 `/skill` chip 仍保留，不影响理解。
- 快照与后端解析结果可能因前端/后端技能列表不一致而不同 → 后端以 `resolve_skill_ids` 结果落库，实时消息以同一请求的选中技能展示；请求失败不会产生该轮历史。
- 任意位置解析可能误判路径/URL → 只匹配精确技能名，且要求 token 前是开头或空白；未知 `/xxx` 不剥离。
- 一条消息多个显式技能会让标识变长 → 允许换行，使用紧凑样式；技能数量上限沿用 `max_session_skills`。
- 技能被改名/删除后历史标识仍显示当时的标题/名称 → 这是快照的预期行为，且不扩大权限。
- 每条回答前多一条标识可能增加视觉噪声 → 仅在该轮有技能时渲染，使用小号 chip 与轻量边框。

## Migration Plan

1. 发布 Alembic 迁移，新增 `messages.skills`（可空）。
2. 发布后端：用户消息写入快照、历史接口返回、任意位置剥离；旧数据保持 `null`。
3. 发布前端：任意位置解析/渲染、每轮标识、移除顶部条。
4. 回滚：前端回退后顶部条恢复；后端列保留不影响旧逻辑；完全回滚时执行迁移 downgrade 删除列。
5. 无数据回填，无停机要求；部署顺序后端先行，前端旧版本会忽略新字段。

## Open Questions

（无）

## 实施后验证（2026-12-09）

- 后端全量：`uv run pytest -q` → **1146 passed**；迁移 head 单一 `a1b2c3d4e5f6`。
- 前端全量：`cd web-console && npm test` → Node 57 passed + Vitest 130 passed；`npm run build` 无警告。
- 真实栈（本地 docker compose，nginx 8080/3000 + 真实 DeepSeek）：
  - 重建 `agent-runtime` 与 `gateway`，迁移新增 `messages.skills`；为 demo 账号新增 `code-review` 技能用于 A/B 验证。
  - 第 1 轮 `/backend-interviewer ...`：回答前只显示后端面试官；第 2 轮 `请用 /code-review ...`（中间位置）：只显示代码审查；第 3 轮无显式调用：显示该轮两个绑定技能快照；第 4 轮末尾 `/code-review`：只显示代码审查；第 5 轮一条消息两个技能标记：回答前显示两个技能。
  - 刷新会话后，5 条回答前的技能标识按轮恢复；用户消息中的技能 chip 保留在任意位置；顶部全局「已加载技能」条已消失；浏览器控制台 0 error / 0 warning。
  - 演示会话（物流知识库）发送带 `@notes/interview-notes.md` 的技能消息：回答前显示本轮技能，回答引用 `shipping-policy.md`；README 效果图已更新。
