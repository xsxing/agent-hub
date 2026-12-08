# Spec Delta

## ADDED Requirements

### Requirement: 文件引用校验与上下文注入

统一 run 请求 SHALL 接受 `file_refs`（工作区相对路径数组）。后端 MUST 只读取当前会话工作区内、普通 UTF-8 文本文件，并限制文件数、单文件大小与总大小；越界路径、目录、缺失文件、二进制或超限文件 MUST 返回 400 `invalid_file_ref`，且 MUST NOT 创建运行。引用内容 MUST 作为本轮模型的数据上下文注入，并与系统指令区分；持久化的用户消息 MUST 保留原始 `@path` 文本。

#### Scenario: 有效文件注入

- **WHEN** 用户发送带 `file_refs=["docs/spec.md"]` 的消息
- **THEN** 本轮模型输入包含该文件内容，用户消息仍以原始 `@docs/spec.md` 文本持久化

#### Scenario: 路径越界

- **WHEN** `file_refs` 包含 `../secret`、绝对路径或工作区外的符号链接
- **THEN** 请求返回 400 `invalid_file_ref`，不创建运行

#### Scenario: 非文本或超限文件

- **WHEN** 引用的是目录、二进制文件，或超过单文件/总大小上限
- **THEN** 请求返回 400 `invalid_file_ref`，错误信息包含可读原因

#### Scenario: 多文件

- **WHEN** 一次请求引用多个合法文件
- **THEN** 模型输入按引用顺序包含全部文件内容，总大小不超过上限

#### Scenario: 没有文件引用

- **WHEN** 请求未提供 `file_refs`
- **THEN** 对话行为与改动前完全一致

#### Scenario: 历史保留原始消息

- **WHEN** 重新读取包含文件引用的会话消息
- **THEN** 历史接口返回原始 `@path` 文本，不返回注入的文件正文
