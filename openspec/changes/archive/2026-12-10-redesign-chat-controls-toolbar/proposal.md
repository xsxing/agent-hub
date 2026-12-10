# Proposal

## Why

`/agents/chat` 与 `/resume` 的对话头部把模型、思考等级、技能、知识库、联网搜索、搜索源和检查点都堆在标题右侧自动换行，控件宽度不一，经常形成两行参差布局；`/resume` 的「我的简历」又使用卡片 + 每行一个红色「删」按钮，列表显得拥挤、操作噪音大。需要把控件重排为一条稳定的工具栏，并把简历列表整理成更紧凑的列表。

## What Changes

- **共用单行控制栏**：新增 `ChatControlsBar`，`/agents/chat` 与 `/resume` 共用。
  - 左侧：模型 / 思考等级紧凑选择组。
  - 中间：技能、知识库、联网搜索统一为同高 chip，**主功能常驻可见**。
  - 搜索源作为联网搜索的子选项，挂在联网搜索 chip 的 `▾` 下拉里，不放进通用「更多」。
  - 检查点/历史使用**始终可见的「历史」图标按钮**（带 tooltip），打开现有历史 / 回退抽屉。
  - 控制栏默认单行，不因控件宽度自动换行成参差的两行；窄屏时在栏内横向滚动，不隐藏主功能、不改变控件顺序；不使用通用「更多」菜单收纳主功能。
- **简历列表紧凑化**：`/resume` 的左栏改为紧凑列表：标题 + 更新时间，选中项用左侧高亮；删除收进每行的 `⋯` 菜单，确认后删除；不再每行常驻红色「删」按钮。标题栏显示简历数量。
- **行为不变**：模型/思考覆盖、技能/知识库绑定、联网搜索开关与搜索源、检查点抽屉、删除确认等既有逻辑与接口保持不变，仅调整布局与入口位置。
- 更新前端组件测试，并在实现后同步 README 效果图。

## Capabilities

### New Capabilities

（无。）

### Modified Capabilities

- `workspace-console`: 新增对话控制栏统一布局与简历列表紧凑布局要求；既有工作区、会话、用量、思考过程、checkpoint 等行为不变。

## Impact

- 前端：新增 `components/ChatControlsBar.vue`、`components/ResumeList.vue`（或等价组件）；调整 `components/AgentChat.vue`、`views/ResumeView.vue`、`components/SkillPicker.vue`、`KnowledgePicker.vue`、`WebSearchToggle.vue`、`WebSearchProviderSelect.vue`、`SessionModelControls.vue` 的展示样式。
- 测试：新增控制栏与简历列表组件测试；更新受影响的页面/交互测试。
- 文档/截图：`README.md` 的对话与简历截图在实现后更新。
- 无后端、API、数据库或权限变更。
