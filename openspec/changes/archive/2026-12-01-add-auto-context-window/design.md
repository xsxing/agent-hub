# Design

## Context

- 设置页原来要求管理员手填 `context_window`，保存到 `model_configs.context_window`；agent 压缩预算优先用它，缺失时用已知模型/供应商预设/保守默认值。
- 供应商 `/models` 是 OpenAI 兼容扩展点；DeepSeek 实测返回 `context_window`、`max_output_tokens` 等字段。现有解析只取 `id`/`name`/`effort`。
- 模型列表会写入 `model_configs.model_options`，供非管理员和刷新后的会话切换控件使用；设置页的 `stores/model.js` 已有模型/effort 选项。

## Goals / Non-Goals

**Goals:**

- 设置页不再要求手填上下文窗口；优先从供应商 `/models` 自动解析并随模型选项保存/展示。
- 供应商未提供时按已知模型/供应商预设兜底；仍未知时使用 agent 的保守默认值。
- 保存配置时自动提交当前模型的窗口，不改变现有数据库结构。

**Non-Goals:**

- 不提供手动覆盖上下文窗口的入口（本次明确移除）。
- 不改 agent 的压缩算法或预算比例。
- 不为未知自定义供应商猜测窗口；无值时使用默认并提示兜底。

## Decisions

### D1 供应商优先、已知模型兜底

- 新增 `model_context_window(model_id, item)`：依次解析 `context_window`、`context_length`、`max_context_length`、`max_input_tokens`；只接受正整数。
- 字段缺失时按 `MODEL_CONTEXT_WINDOWS`（DeepSeek/GLM 常见模型）兜底；预设兜底模型清单也带 `context_window`。
- 理由：DeepSeek 已返回 `context_window`；其它兼容供应商可能用不同字段名，解析多个别名更稳。

### D2 模型选项携带上下文窗口

- `POST /api/admin/model-config/test` 返回的每个模型增加 `context_window`，并随 `model_options` 持久化；`GET /api/model-config/options` 自然返回。
- 理由：设置页与后续保存都从同一份模型选项读取，不需要额外请求。

### D3 设置页只读自动值

- 删除 `context_window` 输入框与前端校验；`selectedContextWindow` 优先取当前模型在模型选项中的 `context_window`，其次取同一模型已保存的值。
- 保存时提交该自动值；显示为 `N tokens（自动获取）` 或兜底提示。
- 理由：用户不需要理解 token 预算；自动值随模型切换。

### D4 无数据库迁移

- 复用 `model_configs.context_window` 与 `model_options`；旧配置没有值时继续按 agent 兜底。
- 设置页首次自动化依赖一次“测试连接”刷新模型选项；保存后即可展示。

## Risks / Trade-offs

- [供应商字段名不一致] → 兼容多个常见字段名；未知供应商用预设/默认并只读提示。
- [模型选项陈旧、没有 context_window] → 已保存的同模型窗口仍可使用；重新测试连接会刷新。
- [移除手动覆盖] → 用户要求纯自动；如遇特殊供应商，可后续以高级选项恢复。
- [上下文窗口改变影响压缩预算] → 只使用供应商/预设值，避免手填错误；agent 仍有保守默认兜底。

## Migration Plan

1. 无数据库迁移；部署 hub-server 与 gateway。
2. 管理员在 `/settings` 测试连接一次，刷新 `model_options` 的 `context_window`；保存配置自动带上。
3. 验证设置页无输入、显示自动值；旧配置无值时显示兜底。回滚只需回退应用。

## Open Questions

（无。）
