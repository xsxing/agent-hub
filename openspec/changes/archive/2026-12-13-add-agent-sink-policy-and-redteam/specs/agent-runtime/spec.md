# Spec Delta

## ADDED Requirements

### Requirement: 运行时在工具执行前应用 sink 策略

运行时 MUST 在每次工具执行前调用 sink 策略；`block` MUST NOT 执行工具并回填可读原因，`require_approval` MUST 进入审批，`allow` 按现有审批策略继续；策略命中信息 MUST 随审批载荷与工具结果可观测。

#### Scenario: 阻断
- **WHEN** sink 策略对某工具返回 `block`
- **THEN** 工具不执行，模型收到“已阻断”观察，运行继续

#### Scenario: 升级审批
- **WHEN** sink 策略返回 `require_approval`
- **THEN** 运行时在工具执行前中断并创建待审批项，审批载荷包含风险信息

#### Scenario: 放行
- **WHEN** sink 策略返回 `allow`
- **THEN** 运行时按现有审批策略决定直接执行或审批，行为不回归

#### Scenario: 策略关闭
- **WHEN** `AGENT_SINK_POLICY_ENABLED=false`
- **THEN** 运行时不调用 sink 策略，保持上一轮行为
