# Spec Delta

## MODIFIED Requirements

### Requirement: 工具默认关闭且按 agent 显式启用

工作区工具 MUST 默认不可用；只有管理员级开关打开且 agent 配置显式启用时，模型才能看到并调用这些工具；聊天、简历、通用与编排 agent MAY 按配置启用，默认仍关闭。

#### Scenario: 默认配置
- **WHEN** 部署未打开工作区开关
- **THEN** 任何 agent 的工具定义中都不出现终端、文件编辑、Glob 或 Grep

#### Scenario: 仅部分 agent 启用
- **WHEN** 管理员打开开关且只有部分 agent 配置启用
- **THEN** 未显式启用的 agent 仍然没有工作区工具；显式启用的 chat/resume/general/planner/executor 可以使用

#### Scenario: chat 与 resume 启用
- **WHEN** 管理员打开全局开关且 chat/resume 的 workspace_tools 为 true
- **THEN** chat 与 resume 的工具定义中可以看到并调用终端、文件编辑、Glob 或 Grep
