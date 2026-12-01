# Spec Delta

## MODIFIED Requirements

### Requirement: 工作区侧栏与切换

`/agents/chat`（统一对话页）与 `/resume` SHALL 显示工作区侧栏；`/chat` MUST 重定向到 `/agents/chat`。侧栏列出当前用户的工作区并明确标记默认工作区。切换工作区 MUST 只展示该工作区的会话；当前选择 MUST 在刷新后恢复。

#### Scenario: 切换工作区
- **WHEN** 用户在侧栏选择另一个工作区
- **THEN** 会话列表与工作区文件视图切换到该工作区

#### Scenario: 刷新恢复
- **WHEN** 用户刷新页面
- **THEN** 仍然停留在刷新前选择的工作区

#### Scenario: 默认工作区标识
- **WHEN** 侧栏渲染工作区列表
- **THEN** 默认工作区有明确标识且始终可见

#### Scenario: 新建工作区后选中
- **WHEN** 用户创建新工作区成功
- **THEN** 侧栏自动选中新工作区并显示空会话状态
