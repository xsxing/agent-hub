# agent-orchestration Specification

## Purpose

定义多 agent 编排的行为契约：Planning/Executor 两阶段工作流、delegate 与 handoff 的控制转移、深度与调用预算限制、权限继承与事件归属，确保多个 agent 协作时可追踪、可终止且不越权。

## Requirements

### Requirement: Planning 与 Executor 两阶段工作流

系统 SHALL 提供 planning 工作流：规划 agent 先使用只读工具产出计划，再通过 delegate 交给 executor 执行；对外响应 MUST 返回最终执行结果，事件流 MUST 同时包含规划与执行阶段，且各阶段标注所属 agent。

#### Scenario: 规划后执行
- **WHEN** 用户向 planning agent 提出需要多步完成的任务
- **THEN** 事件流先出现规划 agent 的计划与只读工具结果，再出现 executor 的工具调用与最终回复

#### Scenario: 规划阶段只读
- **WHEN** planning 阶段尝试调用写工具或删除工具
- **THEN** 这些工具不在规划 agent 的可见工具集中，调用被拒绝或不可用

### Requirement: Delegate 创建子运行

delegate 工具 MUST 在同一会话、同一工作区内启动目标 agent 的子运行，并把目标 agent 的最终文本作为观察结果返回给调用方；子运行 MUST 继承调用方的用户身份与令牌，不得获得额外权限。

#### Scenario: 子运行返回结果
- **WHEN** 父 agent 调用 delegate 指定目标 agent 与任务
- **THEN** 系统启动子运行，完成后把子 agent 的最终文本作为工具结果回填给父 agent

#### Scenario: 共享工作区
- **WHEN** 父 agent 在 workspace 中创建了文件，子 agent 使用工作区工具
- **THEN** 子 agent 能读取父 agent 创建的文件，反之亦然，但都受同一会话工作区边界限制

#### Scenario: 权限不升级
- **WHEN** 子 agent 配置了父 agent 没有的破坏性工具
- **THEN** 系统按子 agent 的 allow/deny 与其身份执行，用户隔离仍由Hub Server强制，不允许跨用户访问

### Requirement: Handoff 转移控制权

handoff 工具 MUST 结束当前 agent 并把控制权交给目标 agent；系统 MUST 保留已有消息与事件，目标 agent 继续处理同一会话；单次运行内 handoff 次数 MUST 有上限。

#### Scenario: 正常交接
- **WHEN** 当前 agent 调用 handoff 指定目标 agent
- **THEN** 当前阶段结束，目标 agent 以已有上下文继续，最终回复来自目标 agent

#### Scenario: 超过交接上限
- **WHEN** 一次运行内 handoff 次数超过上限
- **THEN** 系统停止交接，返回可读错误或固定提示，不再启动新 agent

### Requirement: 深度与调用预算

编排 MUST 限制 delegate 深度与单次会话的总模型调用次数；超过限制时 MUST 终止后续编排并返回明确状态，不得无限递归或持续消耗额度。

#### Scenario: 超过深度
- **WHEN** delegate 链达到最大深度后仍尝试继续 delegate
- **THEN** 该次 delegate 被拒绝并返回错误观察，已有结果保留

#### Scenario: 超过总调用预算
- **WHEN** 编排过程中的模型调用次数达到上限
- **THEN** 运行以 `loop_cap` 或等价状态结束，返回已产生的内容与提示

### Requirement: 事件归属与可追踪

编排产生的每个事件 MUST 标注所属 agent；子运行事件 MUST 额外标注父运行标识；事件顺序 MUST 能还原父子调用关系与时间先后。

#### Scenario: 父子事件可还原
- **WHEN** 一次运行包含 delegate 子运行
- **THEN** 事件流中父 agent 与子 agent 的事件都可区分，子事件可通过父运行标识关联到调用点

#### Scenario: 回放顺序稳定
- **WHEN** 客户端按 id 读取编排事件
- **THEN** 事件顺序与实际发生顺序一致，可据此重建规划与执行阶段

### Requirement: 部分失败不丢失已完成结果

子 agent 失败时 MUST 把错误作为观察结果返回父 agent，而不是让整个会话崩溃；父 agent SHOULD 能基于错误决定重试、换策略或向用户说明。

#### Scenario: 子运行失败
- **WHEN** delegate 的目标 agent 在产生最终回复前失败
- **THEN** 父 agent 收到包含错误类别的工具结果，可继续处理；已完成的父/子事件保留

#### Scenario: 整次运行失败
- **WHEN** 编排层遇到不可恢复错误
- **THEN** 运行记录转为 `error`，已写入事件与用户消息不丢失
