# Tasks

## 1. 后端自动解析

- [x] 1.1 `hub-server/hub_server/model_config.py` 增加 `model_context_window`：解析 `context_window` / `context_length` / `max_context_length` / `max_input_tokens`，只接受正整数。验证：`tests/test_model_config_admin.py` 覆盖供应商值与缺失场景。
- [x] 1.2 增加 DeepSeek/GLM 已知模型窗口映射，并在预设兜底模型清单中输出 `context_window`。验证：`test_test_connection_context_window_falls_back_for_known_model` 通过。
- [x] 1.3 `model_config_admin.py` 在模型列表返回 `context_window`，随 `model_options` 持久化；`/api/model-config/options` 可读。验证：`test_test_connection_success_with_effort`、`test_options_returns_pulled_model_list` 通过。

## 2. 前端与规格

- [x] 2.1 `SettingsView.vue` 删除上下文窗口输入框，改为只读自动值（有值/兜底两种文案）；保存时提交当前模型的自动窗口。验证：`npm run build` 通过，浏览器设置页无输入框。
- [x] 2.2 `stores/model.js` 增加 `contextWindowFor(modelId)`，从模型选项中取值；选择模型后自动更新展示。验证：`npm run build` 通过。
- [x] 2.3 更新 `model-configuration`、`model-provider-presets` 规格与 README / `docs/agent-framework.md` / `web-console/README.md`。验证：`rg 'context_window|上下文窗口'` 描述与实现一致。

## 3. 验证与部署

- [x] 3.1 运行 `uv run pytest -q tests/test_model_config_admin.py`，并补/更新供应商 `context_window` 与兜底测试。验证：35 passed。
- [x] 3.2 运行完整校验 `uv run pytest -q`、`uv run ruff check .`、`uv run mypy`、`cd web-console && npm run build`。验证：727 passed、ruff/mypy/构建通过。
- [x] 3.3 部署远端 hub-server + gateway，管理员测试连接并保存配置；浏览器确认设置页只读显示 131,072 tokens（DeepSeek `deepseek-chat`）。验证：设置页无输入、显示自动值。

## Workflow follow-up

- Archive the change after review.
- Verify the archived specs keep `model-configuration` and `model-provider-presets` intact.
