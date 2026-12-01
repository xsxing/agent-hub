# Proposal

## Why

设置页要求管理员手填「上下文窗口」，容易填错、与模型不匹配，且多数 OpenAI 兼容供应商的 `/models` 已经返回 `context_window`（DeepSeek 实测返回 `context_window`、`max_output_tokens` 等字段）。应自动获取，取不到时按已知模型/供应商预设兜底，不再让用户输入。

## What Changes

- 删除设置页「上下文窗口」输入框，改为只读自动值展示（有值显示数值，取不到显示预设/默认兜底）。
- `测试连接并拉取模型` 解析 `/models` 的 `context_window`（兼容 `context_length`、`max_context_length`、`max_input_tokens`），随模型选项保存与展示。
- 供应商未提供时按已知 DeepSeek/GLM 模型窗口或供应商预设兜底；仍未知时使用保守默认值。
- 保存模型配置时自动提交当前模型的上下文窗口，不再需要人工填写。
- 更新规格、README、`docs/agent-framework.md`、前端 README 与测试。

## Capabilities

### New Capabilities

（无。）

### Modified Capabilities

- `model-configuration`: 上下文窗口由服务端自动解析并保存，设置页不要求手填；模型列表返回 `context_window`。
- `model-provider-presets`: 内置模型清单为已知模型提供 `context_window` 兜底值。

## Impact

- 后端 `hub-server`：`model_config.py`（已知模型窗口、上下文窗口解析）、`model_config_admin.py`（模型列表返回 `context_window`）。
- 前端 `web-console`：`SettingsView.vue`（去掉输入、只读展示）、`stores/model.js`（按模型取上下文窗口）。
- 数据：无 schema 迁移；`model_configs.context_window` 与 `model_options` 继续使用。
- 文档与测试：README、`docs/agent-framework.md`、`web-console/README.md`、`tests/test_model_config_admin.py`。
