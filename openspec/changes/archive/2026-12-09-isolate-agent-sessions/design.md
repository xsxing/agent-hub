# Design

## Context

- 工作区是用户创建的数据边界：会话与工作区文件都归属某个工作区，同一工作区的所有会话共享文件；删除工作区会级联删除其会话与文件。
- `sessions.kind` 就是 agent 名称（chat / resume / general / planner / executor / planning）；`GET /api/workspaces/{id}/sessions` 返回工作区全部会话，前端 `store.sessions` 被侧栏和删除工作区弹窗共用。
- `WorkspaceSidebar` 目前渲染 `store.sessions` 的全部会话，并显示「聊天 / 简历 / agent」徽标；AgentView 与 ResumeView 都直接传入全量列表。
- 用户反馈：侧栏混在一起太杂；但聊天与简历可能需要共用工作区文件，不应为了列表整洁强行拆分工作区。

## Goals / Non-Goals

**Goals:**

- 每个页面侧栏只展示当前 agent 的会话；chat/resume/general 等切换时侧栏随之收窄。
- 移除会话项里重复的 agent 徽标，保留标题与更新时间。
- 删除工作区等跨会话操作仍使用工作区完整会话列表。
- 纯前端改动，无 API/数据库/迁移。

**Non-Goals:**

- 不把 chat 与 resume 拆成不同工作区；不改变工作区文件共享、删除语义或默认工作区规则。
- 不改变会话归属、权限、直接打开会话 URL 的行为。
- 不改变会话列表接口或分页；不做服务端 agent 过滤（见风险）。
- 不实现「把某个会话内容注入当前对话」的引用功能；该功能单独 change 设计（统一 `@` 选择框，区分文件/会话）。

## Decisions

### D1：保持一个工作区，只在展示层按 agent 过滤

工作区是文件/删除/共享边界，不是 agent 边界；聊天与简历可能引用同一份素材。按 agent 拆工作区会引入默认工作区唯一约束、迁移/回填、文件隔离与移动会话语义等大量改动，并会让跨 agent 文件共享消失。因此保留现有工作区模型，只在侧栏按当前 agent 过滤。若用户确实需要文件隔离，可以手动创建多个工作区，两个页面各自选择；系统不强制。

### D2：`WorkspaceSidebar` 新增 `agent` prop 与顶部范围切换

`WorkspaceSidebar` 增加 `agent` prop（当前页面 agent）和内部 `showAll` 状态（默认 false）。`visibleSessions` 在默认视图按 `s.agent === agent` 过滤；`showAll=true` 时显示工作区全部会话。顶部「当前 agent / 全部」切换控制该状态；`agent` 为空时默认视图回退全部（兼容 agent 列表尚未加载的瞬时状态）。AgentView 传 `selected`，ResumeView 传 `"resume"`。理由：默认不杂，需要时可显式查看跨 agent 会话；组件内过滤便于单测，且不改变 `store.sessions` 全量数据。

### D3：徽标条件显示

默认视图所有会话都属于当前 agent，隐藏 `agentLabel` / `agentClass` 徽标；「全部」视图显示 `.ws-agent-badge` 以便区分聊天/简历/其他 agent。会话项保留标题与更新时间；空状态在默认视图显示「当前 agent 还没有会话」，全部视图显示「当前工作区还没有会话」。

### D4：工作区级操作使用完整列表

`useWorkspacePanels.deleteSessions` 继续使用 `store.sessions`（全量），删除工作区弹窗的会话数与移动清单不受侧栏过滤影响；移动/改名会话也继续按会话对象工作。侧栏过滤只影响 `WorkspaceSidebar` 的渲染。

### D5：切换 agent 与会话

AgentView 的 `selected` 变化时 `visibleSessions` 自动重算；`AgentChat` 以 `:key="selected"` 重挂载，新建会话沿用当前 agent。ResumeView 固定 `"resume"`。直接打开其他 agent 的会话 URL 仍由现有会话归属校验处理，不因侧栏过滤改变。

## Risks / Trade-offs

- 前端过滤基于当前已加载的会话（`listWorkspaceSessions` 默认 limit 100）；如果单个工作区超过 100 个会话，较早的当前 agent 会话可能不在本页数据中 → 当前规模可接受；后续需要时分页或改为服务端 `agent` 过滤。
- 侧栏不再显示 agent 徽标 → 当前页面 agent 由标题/下拉体现；用户切页即可看到其他 agent 的会话。
- `agent` 为空时回退显示全部 → agent 列表加载完成后立即收窄，属于瞬时状态。
- 删除工作区弹窗仍显示全部会话 → 这是预期行为，避免漏删其他 agent 的数据。

## Migration Plan

纯前端变更，无数据迁移；回滚只需回退前端版本。AgentView/ResumeView 传参改变，不影响已有会话、工作区或文件。

## Open Questions

（无）

## 实施后验证（2026-12-09）

- 前端全量：`cd web-console && npm test` → Node 57 passed + Vitest 142 passed；`npm run build` 无警告。
- 真实栈（本地 docker compose，nginx 8080/3000）：
  - `/agents/chat` 默认侧栏只显示 chat 会话（5 条），不出现 resume 会话，agent 徽标数量为 0；顶部「当前 agent / 全部」切换可见。
  - 切换到「全部」后显示 chat + resume 共 7 条会话，并显示「聊天 / 简历」徽标；切回「当前 agent」后恢复 5 条 chat 会话、徽标隐藏。
  - `/resume` 默认只显示 resume 会话（1 条），切换到「全部」同样显示跨 agent 会话。
  - 切换 Agent 下拉后侧栏按新 agent 收窄；当前 agent 无会话时显示「当前 agent 还没有会话」空状态。
  - 每轮技能标识、建议动作恢复、知识库引用等既有能力不受影响；浏览器控制台 0 error / 0 warning。
  - README 的 `docs/images/app-chat.png` 与说明已更新为隔离后的侧栏。
