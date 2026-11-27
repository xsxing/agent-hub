# Spec Delta: resume-suggested-actions

## Purpose

简历 agent 在回复的同时给出可点击的后续动作建议，引导用户完成"生成 → 润色 → 保存 → 跟进"的工作流，而不需要用户自己想下一步输入什么。

## ADDED Requirements

### Requirement: 简历回复附带建议动作

`POST /api/resume/chat` 的成功响应 MUST 包含 `suggested_actions` 字段：一个数组，每个元素形如 `{"action": <动作标识>, "label": <按钮文案, 中文>, "message": <点击后作为用户消息发送的完整文本>}`；无建议时 MUST 是空数组。字段缺失或形状不符时，前端 MUST 视为无建议，不得报错。

#### Scenario: 生成简历后建议保存与润色
- **WHEN** 简历 agent 的最终回复包含 ```markdown 代码块或以 `# ` 开头的简历正文，且本次未执行任何工具
- **THEN** 响应的 `suggested_actions` 包含"保存这份简历"与"换一种排版风格"两个动作，每个动作的 `message` 是可直接发送的完整中文指令

#### Scenario: 润色类建议
- **WHEN** 最终回复包含简历正文且未执行工具
- **THEN** `suggested_actions` 还包含至多一个润色类建议（优化工作经历 / 补充量化成果 / 精简到一页，按规则择一）

#### Scenario: 保存后跟进
- **WHEN** 本次回复执行过 `save_resume` 工具（含在循环中）
- **THEN** `suggested_actions` 恰好包含"生成求职信"与"针对某公司定制"两个动作；不含"保存这份简历"（避免重复保存）

#### Scenario: 普通问答不带建议
- **WHEN** 最终回复不含简历正文且未执行工具（例如用户在闲聊或提问）
- **THEN** `suggested_actions` 为空数组

#### Scenario: 循环达到上限
- **WHEN** 简历 agent 达到工具循环上限，回复含"未能完成"
- **THEN** `suggested_actions` 为空数组（不引导用户重复触发会再次失败的操作）

### Requirement: 建议动作在前端渲染为可点击按钮

前端 MUST 在简历对话区（输入框上方）将最近一条 assistant 回复的 `suggested_actions` 渲染为按钮：点击后 MUST 把该动作的 `message` 走同一条发送代码路径发出（与手工输入等效），并清除按钮；用户新发送任意消息后 MUST 清除按钮；`suggested_actions` 缺失、为空或形状不符 MUST 渲染为无按钮。按钮文案使用 `label`。

#### Scenario: 点击按钮即发送
- **WHEN** 用户点击建议动作按钮
- **THEN** 该动作的 `message` 作为用户消息出现在对话中，并按普通发送一样得到 agent 回复；按钮随后消失

#### Scenario: 新消息清除按钮
- **WHEN** 按钮尚在时用户手工发送了一条消息
- **THEN** 建议按钮被清除，不与新发送混淆

#### Scenario: 形状不符不渲染
- **WHEN** 响应中 `suggested_actions` 缺失、不是数组或元素缺 `message`/`label`
- **THEN** 界面不渲染按钮、不报错，对话功能不受影响
