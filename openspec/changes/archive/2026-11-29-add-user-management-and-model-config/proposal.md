# Proposal

## Why

两块能力缺口：① Hub Server只有"第一个注册者是管理员"的隐式角色，没有任何管理界面——无法查看用户、改角色、删用户；② 模型配置写死在代码里（`deepseek.py` 的 `MODEL = "deepseek-chat"`、`BASE_URL`），换模型或调思考等级要改代码重新部署。实测 DeepSeek 当前提供 `deepseek-flash` / `deepseek-v4-pro`（均支持 effort: low/high/max），`deepseek-chat` 是别名；OpenAI 兼容协议的 `reasoning_effort` 参数已验证可用。

## What Changes

- **用户管理（Hub Server，管理员专属）**：
  - 新增管理员 API：列出用户（含角色、创建时间）、修改角色（user/admin）、删除用户（级联删其数据）。不能删自己、不能改自己的角色（防止失去最后一个管理员）；最后一个管理员不可降级/删除。
  - 迁移：`users` 表无结构变化，无需新迁移。
- **模型配置（全局一份，存 PostgreSQL，页面可改）**：
  - Hub Server新增 `model_configs` 表与 CRUD（单一行，id=1）：`provider`（openai-compatible）、`base_url`、`api_key`、`model`、`reasoning_effort`（low/high/max/默认空）。
  - API key 只写不读：响应永远不回传完整 Key（脱敏显示前 4 位 + ***）。
  - agent 每次请求从Tool Bridge / Hub Server取当前配置构造客户端（替换模块级单例常量）；未配置时回退环境变量 `DEEPSEEK_API_KEY` + 默认 `deepseek-chat`，行为向后兼容。
  - 聊天/简历请求带可选 `reasoning_effort` 覆盖（默认用全局配置值）。
- **前端**：
  - `/settings` 页（管理员可见）：模型配置表单（provider 固定 openai-compatible、base_url、api_key 密码框、模型下拉 + "测试连接"按钮、思考等级单选）。
  - `/users` 页（管理员可见）：用户列表 + 角色切换 + 删除。
  - 顶栏按 `user.role === "admin"` 显示"设置 / 用户"入口；路由守卫拦截非管理员。
- ** Alembic 迁移**：Hub Server加 `model_configs` 表。

## Capabilities

### New Capabilities
- `user-management`: 管理员查看/修改角色/删除用户，含自我保护与最后管理员保护。
- `model-configuration`: 全局模型配置（provider/base_url/key/model/思考等级）的存储、管理界面与 agent 运行时读取。

### Modified Capabilities
（无既有 spec 受影响；聊天与简历 agent 的请求路径不破坏，仅配置来源从代码常量变为可配置。）
