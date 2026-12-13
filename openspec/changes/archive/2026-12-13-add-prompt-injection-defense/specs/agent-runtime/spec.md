# Spec Delta

## MODIFIED Requirements

### Requirement: 文件引用校验与上下文注入

统一 run 请求 SHALL 接受 `file_refs`（工作区相对路径数组）。后端 MUST 只读取当前会话工作区内、普通 UTF-8 文本文件，并限制文件数、单文件大小与总大小；越界路径、目录、缺失文件、二进制或超限文件 MUST 返回 400 `invalid_file_ref`，且 MUST NOT 创建运行。引用内容 MUST 作为本轮模型的数据上下文注入，使用统一的不可信内容封装标明来源与信任等级，并与系统指令区分；持久化的用户消息 MUST 保留原始 `@path` 文本。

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

#### Scenario: 引用内容夹带指令

- **WHEN** 被引用文件正文包含要求模型忽略规则或执行外部操作的文本
- **THEN** 该文本位于不可信数据块内，模型只把它当作参考资料

#### Scenario: 闭合标签逃逸

- **WHEN** 被引用文件正文包含数据块的闭合标签
- **THEN** 该标签被转义，不能提前结束数据块或伪造新的来源声明

## ADDED Requirements

### Requirement: 运行事件携带工具来源与信任

运行时 MUST 在 `tool_result` 事件中携带工具来源与信任标记，并在图状态记录本轮是否已观察到不可信内容；缺少这些字段的旧事件 MUST 按未知来源处理，不得被当作可信。

#### Scenario: 工具结果事件

- **WHEN** 模型调用知识库、联网搜索、工作区只读工具、技能读取或 MCP 工具
- **THEN** 对应的 `tool_result` 事件包含来源与 `trust=untrusted`

#### Scenario: 本轮观察状态

- **WHEN** 一次运行中执行过任一返回不可信数据的工具
- **THEN** 图状态记录该运行已观察到不可信内容，审批与前端可读取该状态

#### Scenario: 旧事件兼容

- **WHEN** 客户端读取本变更之前持久化的事件
- **THEN** 缺失来源字段时按未知处理，事件仍可正常读取与展示
