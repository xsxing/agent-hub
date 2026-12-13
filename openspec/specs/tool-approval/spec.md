# tool-approval Specification

## Purpose

在 AI 执行有副作用的工具前引入用户确认：按 agent 与工具配置审批策略，运行暂停并持久化待审批项，用户批准或拒绝后继续，避免不可逆操作未经确认就落库。

## Requirements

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

### Requirement: 待审批项持久化与生命周期

待审批项 MUST 持久化，包含会话、运行、agent、工具名、参数、状态与时间戳；状态 MUST 在 `pending`、`approved`、`rejected`、`expired`、`cancelled` 之间流转。待审批项 MUST NOT 包含令牌或 API Key。

#### Scenario: 创建待审批项

- **WHEN** 运行遇到需要审批的工具调用
- **THEN** 创建一条 `pending` 记录，并写入 `approval_requested` 事件

#### Scenario: 状态只前进一次

- **WHEN** 同一待审批项收到重复或并发的批准/拒绝请求
- **THEN** 只有第一次生效，后续请求幂等返回当前状态，不重复执行工具

### Requirement: Interrupt 暂停与恢复契约

需要审批时图 MUST 通过 LangGraph `interrupt()` 暂停在该工具调用之前，运行保持 `running`；聊天请求 MUST 返回 `requires_approval` 与审批信息，而不是在请求内等待。批准后决策端点 MUST 使用 `Command(resume=...)` 从同一 checkpoint 恢复，使用原参数执行工具并继续；拒绝或超时后 MUST 把可读原因回填，让模型继续或结束，不返回 5xx。一次运行 MAY 多次中断。

#### Scenario: 聊天返回审批

- **WHEN** 图在工具执行前触发 `interrupt()`
- **THEN** 聊天响应返回 `requires_approval`、待审批项 id、工具名与参数摘要

#### Scenario: 批准后继续

- **WHEN** 用户批准待审批的工具调用
- **THEN** 决策端点恢复同一 thread，工具执行一次，返回最终回复或下一次审批

#### Scenario: 拒绝后回填

- **WHEN** 用户拒绝工具调用
- **THEN** 图恢复后不执行该工具，回填"用户拒绝了该操作"并继续后续步骤

#### Scenario: 审批超时

- **WHEN** 待审批项超过配置的等待时间仍未决策
- **THEN** 后台清理任务把它置为 `expired` 并按拒绝恢复图，运行继续

### Requirement: 审批 API 与前端交互

系统 MUST 提供查询会话待审批项与提交决策的接口；决策接口 MUST 恢复图并返回最终回复或下一次 `requires_approval`。只有会话所有者可以查询和决策，越权 MUST 返回 404。前端 MUST 在收到 `requires_approval` 后展示工具名、参数摘要、批准与拒绝按钮，并在决策后展示恢复得到的回复或继续审批。

#### Scenario: 查询待审批项

- **WHEN** 前端恢复会话时查询待审批项
- **THEN** 返回当前 `pending` 项及其工具名与参数摘要

#### Scenario: 决策后返回结果

- **WHEN** 用户批准或拒绝并调用决策端点
- **THEN** 响应包含恢复后的聊天结果，或下一次审批信息

#### Scenario: 越权决策

- **WHEN** 非会话所有者尝试批准或拒绝待审审批项
- **THEN** 返回 404，不改变状态

### Requirement: 审批与取消、checkpoint 的联动

取消运行 MUST 把该运行所有 `pending` 审批置为 `cancelled`，并通过恢复图或更新状态让运行终止；审批决策 MUST 写入 `approval_resolved` 事件并被后续 checkpoint 记录，回退到审批之前的 checkpoint 时 MUST 删除其后的审批记录。

#### Scenario: 取消等待中的运行

- **WHEN** 用户取消一个正在等待审批的运行
- **THEN** 待审批项变为 `cancelled`，图不再执行该工具，运行以 `cancelled` 结束

#### Scenario: 回退删除审批

- **WHEN** 用户回退到某次审批之前的 checkpoint
- **THEN** 该审批记录与对应事件被删除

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

### Requirement: 审批载荷包含 sink 风险信息

sink 策略要求审批时，待审批项 MUST 包含 `risk_level`、`risk_reason` 与 `sink_decision`；这些字段 MUST 出现在聊天响应、审批查询接口与前端审批卡片中，旧审批缺少字段时 MUST 按默认风险处理。

#### Scenario: 风险字段透出
- **WHEN** sink 策略返回 `require_approval` 并创建审批
- **THEN** 聊天响应与审批查询接口都返回风险等级、原因与决策

#### Scenario: 前端展示
- **WHEN** 用户看到高风险审批卡片
- **THEN** 卡片显示风险等级与命中原因，并保留完整操作内容

#### Scenario: 旧审批兼容
- **WHEN** 读取本变更之前的审批记录
- **THEN** 缺少风险字段时不报错，按默认风险展示
