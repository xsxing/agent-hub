# Spec Delta

## ADDED Requirements

### Requirement: 缓存命中率

会话用量查询 MUST 返回缓存命中、未命中与写入 token 的汇总，以及缓存命中率。命中率 MUST 按 `hit / (hit + miss)` 计算；缺少未命中 token 时按 `hit / prompt_tokens` 计算；两者都不可用时 MUST 不返回命中率。会话用量查询 MUST NOT 返回金额或成本口径。

#### Scenario: 计算命中率

- **WHEN** 会话汇总得到 `cache_hit_tokens=400`、`cache_miss_tokens=600`
- **THEN** 用量查询返回两项汇总值以及 `0.4` 的缓存命中率

#### Scenario: 多运行聚合

- **WHEN** 同一会话的多次运行分别记录缓存命中与未命中 token
- **THEN** 用量查询先累加 token，再按汇总值计算命中率，而不是平均各次运行的比例

#### Scenario: 缺少未命中 token

- **WHEN** 汇总只有 `cache_hit_tokens` 与 `prompt_tokens`
- **THEN** 命中率按 `cache_hit_tokens / prompt_tokens` 计算

#### Scenario: 无法计算命中率

- **WHEN** 会话没有任何缓存 token 或 prompt token
- **THEN** 用量查询不返回命中率字段，其余用量字段正常返回

#### Scenario: 不返回成本

- **WHEN** 会话用量查询返回缓存 token 与命中率
- **THEN** 响应不包含 `cost` 或 `cost_basis` 字段

## REMOVED Requirements

### Requirement: 缓存命中率与成本

**Reason**: 后端不再计算、估算或返回金额，避免维护随供应商调整的单价表。

**Migration**: 使用新增的「缓存命中率」要求；缓存 token 与命中率字段保持不变。
