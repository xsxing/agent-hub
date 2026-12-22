# Proposal

## Why

当前跨会话 `@` 引用只能读取被引用会话最近 12 条消息（单会话 4000 字、总计 8000 字，见 issue #4），长对话中早期确定的需求或架构会被挤出上下文；用户也无法在发送前确认实际注入的内容、长度、Token 与截断情况，源会话后续变化后历史引用更难追溯。

## What Changes

- `@` 引用会话后支持两种方式：引用最近对话（保留现有行为）或自定义选择历史消息（单条、多条或连续区间）。
- 发送前提供引用内容预览：具体消息、字符数、预计 Token 消耗与是否存在截断。
- 用户消息持久化本次实际引用内容快照（会话、标题、所选消息与角色正文、字符数、截断标记），后续源会话变化不影响历史追溯。
- 历史消息操作增加「引用到新会话」与「引用到已有会话」快捷入口。
- 预览与发送共用同一套解析与裁剪逻辑；权限、工作区与安全封装约束保持不变。

## Capabilities

### New Capabilities

### Modified Capabilities

- `session-references`: 扩展消息级选择、引用预览、内容快照与历史消息快捷引用入口。

## Impact

- 后端：`agent-runtime/agent_runtime/session_refs.py`、`app.py`、请求模型与消息快照结构。
- 前端：`web-console` 的 `FileReferencePicker`、`useFileMention`、`AgentChat`、`ResumeView`、`MessageBubble` 与相关 API。
- 测试：后端会话引用/接口测试，前端选择器、预览与历史恢复组件测试。
