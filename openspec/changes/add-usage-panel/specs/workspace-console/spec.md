# Spec Delta

## ADDED Requirements

### Requirement: 会话用量摘要与明细

`/agents/chat` 与 `/resume` SHALL 展示会话用量面板。紧凑摘要 MUST 展示输入 token、输出 token、成本与缓存命中率（可用时）；展开明细 MUST 展示总 token、缓存命中/未命中/写入 token、成本口径、耗时、模型调用次数、运行数与缓存重置原因。面板 MUST NOT 阻塞对话输入或历史浏览。

#### Scenario: 展示摘要

- **WHEN** 会话用量接口返回 token、成本与缓存命中率
- **THEN** 面板摘要显示输入/输出 token、成本与命中率

#### Scenario: 展开明细

- **WHEN** 用户展开用量面板
- **THEN** 显示缓存命中/未命中/写入 token、成本口径、耗时、调用次数、运行数与重置原因

#### Scenario: 简历页同样展示

- **WHEN** 用户在 `/resume` 打开一个已运行的会话
- **THEN** 简历页展示与聊天页一致的使用量面板

### Requirement: 用量刷新与降级

面板 MUST 在会话加载、成功运行结束、审批决策结束与 checkpoint 恢复后刷新。供应商未上报缓存字段时 MUST 显示“未上报”而不是 0% 命中率；没有运行数据时 MUST 显示空状态；加载失败 MUST 显示可读错误且不阻塞对话。

#### Scenario: 运行完成后刷新

- **WHEN** 一次聊天或简历运行以 completed 结束
- **THEN** 面板重新读取并展示最新用量

#### Scenario: 缓存未上报

- **WHEN** 用量响应没有缓存命中率或缓存 token 全为 0 且没有上报标记
- **THEN** 面板显示“未上报”，不显示 0%

#### Scenario: 空会话

- **WHEN** 会话还没有任何运行
- **THEN** 面板显示“暂无用量”空状态，不显示错误

#### Scenario: 加载失败

- **WHEN** 用量接口失败
- **THEN** 面板显示可读错误，聊天输入与历史仍可用

### Requirement: 成本口径与缓存重置原因可读

面板 MUST 把 `cost_basis` 映射为可读说明（`cache_aware` 表示已按缓存价，`upper_bound` 表示未计缓存优惠的上限估算），并把 `cache_reset_reasons` 的键映射为可读标签；没有重置原因时 MUST 隐藏该区块。

#### Scenario: 成本口径

- **WHEN** 用量响应返回 `cost_basis=cache_aware` 或 `upper_bound`
- **THEN** 面板显示对应的可读说明

#### Scenario: 重置原因

- **WHEN** 用量响应返回压缩、memory、前缀、模型或供应商变化的重置计数
- **THEN** 面板以可读标签展示计数

#### Scenario: 无重置原因

- **WHEN** 响应没有缓存重置原因
- **THEN** 面板不展示重置原因区块
