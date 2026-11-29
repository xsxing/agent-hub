# Tasks

## 1. 预设目录与 provider 存储（Hub Server）

- [x] 1.1 TDD：在 `hub-server/hub_server/model_config.py` 增加 `PROVIDER_PRESETS`（deepseek / glm / custom，含 base_url / supports_effort / fallback_models）与 `derive_provider(base_url)`；测试覆盖精确匹配、尾斜杠、未知 URL → `custom`。验证：新增单测通过。
- [x] 1.2 Alembic 迁移：给 `model_configs` 加可空 `provider` 列（`down_revision = e8f2a6c4b9d1`）。验证：`alembic upgrade head` 与 `downgrade -1` 往返成功，ORM 列存在。
- [x] 1.3 扩展保存/读取：`save_config` 接受 `provider`（预设强制预设 base_url、`custom` 必须带 base_url），`public_view` 返回 provider（列空时按 base_url 推导）。验证：保存/读取/历史兼容测试通过。
- [x] 1.4 新增 `GET /api/model-config/providers`（登录可读、不含 Key），返回预设目录；README 接口清单补充该端点与 provider/base_url 规则。验证：接口测试覆盖 401 与返回内容，README 与实现一致。
- [x] 1.5 `POST /api/admin/model-config` 校验 provider 合法值：非法值 400，`custom` 缺 base_url 400，预设忽略客户端传给的其他 base_url。验证：对应参数校验测试通过。

## 2. 测试连接的预设兜底

- [x] 2.1 TDD：扩展 `POST /api/admin/model-config/test` 接受可选 `provider`，按预设取 base_url；逐分支测试 `200 非空 → source=remote`、`401/403 → 401 不兜底`、`404/405 → 内置清单 source=preset`、`200 空 → 内置清单`、`网络/5xx → 502 不兜底`。
- [x] 2.2 成功（含兜底）后把最终列表写入 `model_options` 并把 `source` 返回给页面；README 增加"内置清单兜底"说明。验证：测试断言 `/api/model-config/options` 能读到兜底列表，文档与行为一致。

## 3. reasoning_effort 兼容（Hub Server + agent）

- [x] 3.1 `resolve_effective()` 与 `GET /api/model-config/current` 增加 `supports_effort`（按 provider 推导）；测试 deepseek=true、glm=false、custom=true。验证：接口测试通过。
- [x] 3.2 agent `merge()` 在 `supports_effort is False` 时清空全局与会话的 `reasoning_effort`；测试 GLM 不下发、DeepSeek 保留。验证：`tests/test_agent_model_config.py` 与生产路径测试通过。
- [x] 3.3 保存 GLM 配置时清空 `reasoning_effort`，`/options` 返回 `supports_effort` 并保持 effort 为空；README 与前端 README 补充 GLM 行为。验证：保存/读取测试通过，文档与行为一致。

## 4. 前端供应商预设

- [x] 4.1 `api/model.js` 增加 `getModelProviders()`，保存与测试连接请求携带 `provider`；`stores/model.js` 保存 providers、当前 provider、`supportsEffort`。验证：`npm run build` 通过，联调时网络请求含 provider。
- [x] 4.2 `SettingsView.vue`：供应商下拉；选 DeepSeek/GLM 自动填并只读 base_url，选自定义可编辑；已保存配置按 provider/base_url 回显；`source="preset"` 时显示"使用内置模型清单"提示。验证：`npm run build` 干净，真实栈/浏览器检查三种供应商切换与回显。
- [x] 4.3 `SettingsView.vue` 与 `SessionModelControls.vue` 在 `supports_effort=false` 时隐藏思考等级，并发送空值。验证：`npm run build` 干净，浏览器检查 GLM 下两个页面都无思考等级、DeepSeek 下有。
- [x] 4.4 更新 `web-console/README.md`：供应商预设、自动 base_url、兜底提示、GLM 隐藏思考等级。验证：文档描述与页面实际行为一致。

## 5. 集成验证

- [x] 5.1 全量 `uv run pytest -q` 通过，`npm run build` 无警告。验证：命令输出全绿。
- [x] 5.2 真实栈验收：用 mock 供应商分别模拟 `/models` 的 200 / 401 / 404 / 200 空列表；验证 DeepSeek 与 GLM 预设保存/回显、历史配置推导、兜底与来源提示、GLM 不下发 effort、会话控件隐藏、切换预设即时生效。验证：验收脚本全过并记录结果。

## Workflow follow-up

- 变更完成并满足项目评审要求后，执行 `openspec archive add-model-provider-presets` 归档。
- 归档后运行 `openspec validate --all` 与相关测试，确认主 specs 更新无误。
