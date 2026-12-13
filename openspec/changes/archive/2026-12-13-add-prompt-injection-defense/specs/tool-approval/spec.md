# Spec Delta

## MODIFIED Requirements

### Requirement: 按 agent 与工具配置审批策略

每个 agent MUST 能配置审批策略：`destructive`（默认，写操作与标记为 destructive 的工具需要审批）、`all`（所有工具）或 `none`（不审批），并可用显式工具名列表覆盖。只读工具在默认策略下 MUST 直接执行。当本轮已观察到不可信内容时，`terminal`、`file_editor` 与删除类工具 MUST 强制进入审批，即使 agent 策略为 `none`。

#### Scenario: 默认拦截写工具

- **WHEN** agent 使用默认策略并要求执行 `save_resume` 或 `create_order`
- **THEN** 运行暂停并创建待审批项，工具不会先执行

#### Scenario: 只读工具直接执行

- **WHEN** agent 使用默认策略并要求执行 `list_resumes` 等只读工具
- **THEN** 工具直接执行，不创建待审批项

#### Scenario: agent 配置为全部审批

- **WHEN** agent 策略为 `all`
- **THEN** 任意工具调用都先进入待审批状态

#### Scenario: 不可信内容后的高危工具

- **WHEN** 本轮读取过网页、知识库、工作区文件或其他不可信内容，随后模型要求执行 `terminal`、`file_editor` 或删除类工具
- **THEN** 即使 agent 策略为 `none`，该工具仍进入待审批状态

#### Scenario: 无不可信影响

- **WHEN** 本轮没有观察到不可信内容且 agent 策略为 `none`
- **THEN** 审批行为与改动前一致

## ADDED Requirements

### Requirement: 审批载荷包含完整风险详情

待审批项 MUST 包含工具名、可展开的完整操作内容（完整命令、目标路径或变更内容）、参数摘要、来源与是否受不可信内容影响；MUST NOT 只保留截断后的参数摘要。凭据与令牌字段 MUST 继续脱敏。

#### Scenario: 终端命令完整展示

- **WHEN** 模型要求执行一条超过摘要长度的终端命令
- **THEN** 待审批项包含完整命令，而不只是前 200 字符

#### Scenario: 文件变更详情

- **WHEN** 模型要求创建、替换或插入文件
- **THEN** 待审批项包含目标路径与变更内容预览

#### Scenario: 受影响标记

- **WHEN** 本次运行已观察到不可信内容
- **THEN** 待审批项标记为受不可信内容影响

#### Scenario: 凭据脱敏

- **WHEN** 工具参数包含 token、key、secret 或 password 字段
- **THEN** 审批载荷中这些字段仍显示为脱敏值

### Requirement: 审批界面展示完整风险与影响来源

前端 MUST 在审批卡片展示完整操作内容、工具来源与受不可信内容影响时的警告；用户 MUST 能在决策前展开查看完整命令、路径或变更内容。

#### Scenario: 受影响审批警告

- **WHEN** 待审批项标记为受不可信内容影响
- **THEN** 审批卡片显示明确警告，说明该操作可能由外部内容触发

#### Scenario: 展开完整内容

- **WHEN** 用户点击查看详情
- **THEN** 展示完整命令、目标路径或变更内容，不静默截断关键参数

#### Scenario: 长内容可读

- **WHEN** 操作内容超出一屏
- **THEN** 提供可滚动或可展开区域，批准与拒绝按钮保持可用

#### Scenario: 无影响的写操作

- **WHEN** 审批项不受不可信内容影响
- **THEN** 不显示影响警告，审批界面其余行为保持不变
