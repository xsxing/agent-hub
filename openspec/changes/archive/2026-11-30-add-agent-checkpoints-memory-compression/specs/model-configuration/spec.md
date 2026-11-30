# Spec Delta

## MODIFIED Requirements

### Requirement: 全局模型配置（单份）

系统 MUST 支持一份全局模型配置，持久化在 PostgreSQL（Hub Server 新增 `model_configs` 表，单一行）：`base_url`、`api_key`（加密存储）、`model`、`reasoning_effort`（low/high/max，或空表示模型默认），以及可选的 `context_window`（正整数，表示该模型的上下文 token 上限）。API 响应 MUST 永不回传完整 api_key（仅脱敏摘要）。无任何配置时，agent MUST 回退到部署环境变量（`DEEPSEEK_API_KEY`）与默认模型 `deepseek-chat`，行为与现状一致。

#### Scenario: 管理员保存配置

- **WHEN** 管理员提交 base_url / api_key / model / reasoning_effort / context_window
- **THEN** 保存成功；api_key 以 Fernet 加密（密钥从 `JWT_SECRET` 派生）落库；读取接口返回 api_key 为脱敏形式（前 4 位 + `***`，未设置时为空），context_window 原样返回或为空

#### Scenario: 未配置时回退

- **WHEN** 从未保存过配置（或配置缺 api_key）
- **THEN** agent 用环境变量 `DEEPSEEK_API_KEY` + `deepseek-chat` 调用，与现有行为一致

#### Scenario: 保存后立即生效

- **WHEN** 管理员保存新配置后，任意用户发起聊天
- **THEN** agent 使用新配置（新 base_url / model / effort / context_window）调用，无需重启服务

#### Scenario: 上下文窗口用于压缩预算

- **WHEN** 模型配置了 `context_window`
- **THEN** agent 的上下文压缩按该窗口计算预算；未配置时使用供应商预设或保守默认值
