# Spec Delta

## ADDED Requirements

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
