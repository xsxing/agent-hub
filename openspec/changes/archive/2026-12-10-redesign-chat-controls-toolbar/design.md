# Design

## Context

`/agents/chat` 与 `/resume` 目前把 `SessionModelControls`、`SkillPicker`、`KnowledgePicker`、`WebSearchToggle`、`WebSearchProviderSelect` 和「检查点」按钮直接放进标题右侧的 `flex-wrap` 容器，宽度不一致时自然换行，形成参差的两行。`/resume` 左栏的简历列表是卡片 + 每行常驻红色「删」按钮。动机见 `proposal.md`，行为契约见 delta spec。

## Goals / Non-Goals

**Goals:**

- 对话页与简历页共用一条稳定的单行控制栏。
- 模型/思考、技能、知识库、联网搜索在同一行；搜索源与检查点收进「更多」弹层。
- 简历列表改为紧凑行 + `⋯` 删除菜单，选中态清晰。
- 不改变任何绑定、持久化、检查点、删除确认等行为。

**Non-Goals:**

- 不改后端、API、数据模型或权限。
- 不新增模型/技能/知识库/搜索能力。
- 不重做整个三栏布局或预览区；只调整控制栏与简历列表。
- 不引入新的 UI 框架或依赖。

## Decisions

### D1：新增共用 `ChatControlsBar`

控制栏组件接收与现有控件相同的 props/事件（kind、agent、sessionId、disabled、skills、knowledgeBases、webSearch 状态、provider 列表、checkpoint 状态等），内部组合现有 `SessionModelControls`、`SkillPicker`、`KnowledgePicker`、`WebSearchToggle`，把 `WebSearchProviderSelect` 作为联网搜索 chip 的附加下拉，并保留一个始终可见的「历史」图标按钮。`AgentChat` 与 `ResumeView` 只负责传入状态与监听事件，避免两套布局再次分叉。

### D2：单行布局与窄屏策略

控制栏使用 `display: flex; flex-wrap: nowrap; overflow-x: auto;`，控件统一高度（约 30px）与间距；模型/思考为一组，资源 chips 为一组，中间用细分隔线或间距区分，「更多」固定在右侧。窄屏时不换行，控制栏内部横向滚动，保证控件顺序和可访问性；不使用会改变顺序的 `flex-wrap`。

### D3：子选项挂在对应控件上，不设通用「更多」

搜索源是联网搜索的子选项：在联网搜索 chip 旁显示一个 `▾`，点击后下拉选择 provider（仅当有多个 provider 时显示）；主开关和 chip 始终可见。检查点/历史使用一个始终可见的「历史」图标按钮（带 tooltip/aria-label），点击打开现有历史 / 回退抽屉，复用抽屉开关，不新增数据请求。这样主功能不会被藏进「更多」，子选项也仍可发现。

### D4：`ResumeList` 紧凑列表

把 `/resume` 左栏列表抽成 `ResumeList` 组件（或等价内聚实现）：每行为标题 + 更新时间，选中项用左侧高亮和浅色背景；行尾 `⋯` 菜单包含「删除」，删除仍走现有确认流程与接口。标题栏显示 `我的简历 (N)`。列表滚动区域与空/加载/错误状态保持现状。

### D5：只改展示，不改行为

模型/思考覆盖、技能/知识库多选、联网搜索开关与 provider、检查点抽屉、删除确认、会话切换等全部沿用现有逻辑。组件重构仅改变 DOM 结构与样式，不改变事件载荷或 API 调用时机。

## Risks / Trade-offs

- **窄 chat 栏下弹层可能被裁切**：控制栏所在列宽度较窄，搜索源下拉与历史抽屉需要右对齐并允许在视口内翻转/滚动；实现时用与现有 picker 相同的定位策略。
- **控制栏横向滚动不够直观**：单行优先会牺牲部分可见性；通过收紧标签和图标化降低宽度，必要时后续再加响应式折叠。
- **两页共享组件带来 props 较多**：用明确的 props/事件契约和组件测试约束，避免两页行为分叉。
- **简历列表改动影响删除入口发现性**：`⋯` 菜单需要清晰的 title/aria-label，并保留二次确认与删除中状态。

## Migration Plan

无数据或接口迁移。前后端无需联动，只发布前端；发布后更新 README 的对话与简历截图。
