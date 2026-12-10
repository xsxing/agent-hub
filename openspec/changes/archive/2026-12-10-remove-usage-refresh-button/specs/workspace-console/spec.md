# Spec Delta

## ADDED Requirements

### Requirement: 流式运行中的用量实时更新

`/agents/chat` 与 `/resume` 的用量面板 SHALL 在流式运行过程中消费服务端 `usage` 事件并更新；每次模型调用结束后 MUST 展示包含本次运行已产生用量的会话累计值，MUST NOT 等到运行结束才显示。运行以 completed 结束后 MUST 以 `/usage` 聚合结果为准；审批中断时 MUST 保留最后一次实时快照，不得回退为不含本次运行的旧值。

#### Scenario: 流式更新

- **WHEN** 流式运行中一次模型调用结束并收到 `usage` 事件
- **THEN** 面板显示更新后的累计 token、缓存用量与缓存命中率，无需手动刷新

#### Scenario: 完成校正

- **WHEN** 一次聊天或简历运行以 completed 结束
- **THEN** 面板以 `/usage` 聚合结果重新加载并覆盖实时快照

#### Scenario: 审批中断保留快照

- **WHEN** 流式运行以 requires_approval 中断
- **THEN** 面板保留最后一次实时快照，不回退到不含本次运行的聚合值

### Requirement: 缓存重置原因可读

面板 MUST 把 `cache_reset_reasons` 的键映射为可读标签；没有重置原因时 MUST 隐藏该区块。

#### Scenario: 重置原因

- **WHEN** 用量响应返回压缩、memory、前缀、模型或供应商变化的重置计数
- **THEN** 面板以可读标签展示计数

#### Scenario: 无重置原因

- **WHEN** 响应没有缓存重置原因
- **THEN** 面板不展示重置原因区块

## MODIFIED Requirements

### Requirement: 会话用量摘要与明细

`/agents/chat` 与 `/resume` SHALL 展示会话用量面板。紧凑摘要 MUST 展示输入 token、输出 token 与缓存命中率（可用时）；展开明细 MUST 展示总 token、缓存命中/未命中/写入 token、耗时、模型调用次数、运行数与缓存重置原因。面板 MUST NOT 展示金额或成本口径，MUST NOT 阻塞对话输入或历史浏览。

#### Scenario: 展示摘要

- **WHEN** 会话用量接口返回 token、缓存用量与缓存命中率
- **THEN** 面板摘要显示输入/输出 token 与命中率，不显示金额

#### Scenario: 展开明细

- **WHEN** 用户展开用量面板
- **THEN** 显示缓存命中/未命中/写入 token、耗时、调用次数、运行数与重置原因，不显示金额或成本口径

#### Scenario: 简历页同样展示

- **WHEN** 用户在 `/resume` 打开一个已运行的会话
- **THEN** 简历页展示与聊天页一致的使用量面板

#### Scenario: 不展示金额

- **WHEN** 用量响应包含 `cost` 或 `cost_basis`
- **THEN** 面板不渲染金额与成本口径文案

### Requirement: 用量刷新与降级

面板 MUST 在会话加载、成功运行结束、审批决策结束与 checkpoint 恢复后自动刷新，MUST NOT 提供手动刷新控件。供应商未上报缓存字段时 MUST 显示“未上报”而不是 0% 命中率；没有运行数据时 MUST 显示空状态；自动刷新失败 MUST 显示可读错误且不阻塞对话。

#### Scenario: 运行完成后刷新

- **WHEN** 一次聊天或简历运行以 completed 结束
- **THEN** 面板重新读取并展示最新用量

#### Scenario: 无手动刷新控件

- **WHEN** 用户在 `/agents/chat` 或 `/resume` 打开一个已加载的会话
- **THEN** 用量面板不显示「刷新」按钮，用量仍随会话加载、运行完成、审批决策与 checkpoint 恢复自动更新

#### Scenario: 缓存未上报

- **WHEN** 用量响应没有缓存命中率或缓存 token 全为 0 且没有上报标记
- **THEN** 面板显示“未上报”，不显示 0%

#### Scenario: 空会话

- **WHEN** 会话还没有任何运行
- **THEN** 面板显示“暂无用量”空状态，不显示错误

#### Scenario: 加载失败

- **WHEN** 自动刷新时用量接口失败
- **THEN** 面板显示可读错误（不提供重试按钮），聊天输入与历史仍可用

## REMOVED Requirements

### Requirement: 成本口径与缓存重置原因可读

**Reason**: 用量面板不再展示金额与成本口径，价格随供应商调整而变化；重置原因保留为独立要求。

**Migration**: 使用新增的「缓存重置原因可读」要求；`cost` 与 `cost_basis` 字段仍由接口返回，但前端不再展示。
