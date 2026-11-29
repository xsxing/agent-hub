# Proposal

## Why

现在管理员配置模型必须手填 `base_url`，容易填错——尤其 GLM 的 OpenAI 兼容地址带 `/api/paas/v4`，凭记忆很难写对。用户真正关心的是"用 DeepSeek 还是 GLM"，而不是记每家供应商的地址。把供应商做成首选下拉、地址自动带出，能把配置从"查文档抄 URL"降为"选供应商 + 填 Key"。

另外，GLM 是否提供 OpenAI 兼容的 `/models` 端点没有保证；如果只走实时拉取，GLM 用户点"获取模型列表"可能直接失败。需要内置模型清单兜底，保证"选完供应商、填完 Key、点一下就有模型可选"。

## What Changes

- **供应商下拉**：`/settings` 模型配置表单新增 `DeepSeek` / `GLM` / `自定义`。
  - 选 DeepSeek 或 GLM：`base_url` 自动填充为预设地址并只读；切换预设时同步替换。
  - 选自定义：恢复手动填写 `base_url`，保留现有任意 OpenAI 兼容供应商能力。
- **供应商预设目录**（后端单一来源）：`id`、显示名、默认 `base_url`、是否支持 `reasoning_effort`、内置模型清单。新增只读接口供前端读取，避免前后端各写一份。
- **持久化 provider**：保存/读取配置时带 `provider`；历史配置按 `base_url` 识别预设，匹配不到视为 `custom`，**不破坏已有数据**。
- **拉取模型列表的兜底**：
  - 仍先请求 `{base_url}/models`；
  - `401/403` → 仍报"密钥无效或无权限"，**不兜底**；
  - `404/405`（供应商不提供该端点）或 `200` 但列表为空 → 回退到该预设的内置模型清单，响应标记来源为 `preset`，页面提示"使用内置模型清单"；
  - 网络失败/5xx → 报错，不兜底（无法判断 Key 是否有效）。
- **`reasoning_effort` 兼容**：预设声明是否支持；GLM 预设默认不支持，页面隐藏思考等级，并在保存与会话覆盖时清空该值，避免向 GLM 发送不支持的参数导致 400。
- **会话切换控件**：模型选项仍来自已保存的模型列表；GLM 下不展示思考等级。
- **文档**：README 与前端 README 补充供应商预设、地址自动带出与兜底说明。

## Capabilities

### New Capabilities

- `model-provider-presets`: 供应商预设目录与选择（DeepSeek / GLM / 自定义）、选择后自动带出 base_url、按预设拉取模型列表并在端点不可用时用内置清单兜底、按预设处理 reasoning_effort 兼容性，以及历史配置的 provider 回显与兼容。

### Modified Capabilities

（无。基础 `model-configuration` 能力由仍在进行中的 `add-user-management-and-model-config` 变更引入，尚未归档到主 specs；本变更只新增"供应商预设"这一独立行为。）

## Impact

- **后端（Hub Server）**：`model_config.py`（预设常量与解析、provider 保存/读取、effort 兼容）、`model_config_admin.py`（预设元数据接口、测试连接兜底）、`models.py` + 新 Alembic 迁移（`model_configs.provider` 可空列）。
- **前端**：`SettingsView.vue`（供应商下拉、地址只读联动、兜底提示、effort 显隐）、`stores/model.js`、`api/model.js`。
- **测试**：预设解析与历史兼容、provider 回显、`/models` 成功 / 401 / 404 / 空列表各分支、GLM effort 清理、会话覆盖回归。
- **文档**：README、`web-console/README.md`。
- **不涉及**：agent 与Tool Bridge的配置读取契约（仍读 `base_url/api_key/model/effort`）；会话覆盖表结构不变。
