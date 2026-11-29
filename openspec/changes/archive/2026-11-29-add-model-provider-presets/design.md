# Design

## Context

上一变更已落地全局模型配置：`model_configs` 单行（`base_url` / `api_key_cipher` / `model` / `reasoning_effort` / `model_options` / `updated_at`），管理端点 `GET/POST /api/admin/model-config`、`POST /api/admin/model-config/test`，以及登录用户可读的 `GET /api/model-config/options` 和 agent 用的 `GET /api/model-config/current`。前端 `/settings` 目前手填 `base_url`；测试连接会把拉到的模型列表持久化到 `model_options`。

agent 侧由 `merge(backend, session_override)` 合并全局配置与会话覆盖，`/current` 返回 `base_url/api_key/model/reasoning_effort/source`。

约束：文档 zh-CN；API Key 永不回传明文；Fernet 密钥由 `JWT_SECRET` 派生；测试使用独立 PostgreSQL 库并迁移到 head。上一变更 `add-user-management-and-model-config` 已完成但未归档，主 specs 尚无 `model-configuration`，因此本变更以独立新 capability 交付（见 proposal.md）。

## Goals / Non-Goals

**Goals:**

- 供应商预设成为后端单一来源：id、显示名、默认 `base_url`、是否支持 `reasoning_effort`、内置模型清单。
- 选择预设自动带出 `base_url`；`provider` 持久化并兼容历史配置。
- `/models` 不可用时按预设内置清单兜底，同时区分密钥错误与网络错误。
- GLM 等不支持思考等级的预设，从配置页到 agent 调用都不下发 `reasoning_effort`。

**Non-Goals:**

- 不引入新 SDK；仍用现有的 `requests` 请求 `/models`。
- 不做多供应商并行/路由；全局仍是单选。
- 不改变会话覆盖表结构，也不提供会话级改 `base_url` / Key。
- 不做供应商自动探测；由用户显式选择。

## Decisions

### 1. 预设目录放后端常量 + 只读接口

在 `hub-server/hub_server/model_config.py` 定义 `PROVIDER_PRESETS`，新增 `GET /api/model-config/providers`（登录可读，不含任何 Key），返回每项的 `id / name / base_url / supports_effort / fallback_models`。

初始值：

| id | base_url | supports_effort | fallback_models |
|---|---|---|---|
| `deepseek` | `https://api.deepseek.com` | true | `deepseek-chat`、`deepseek-flash`、`deepseek-v4-pro` |
| `glm` | `https://open.bigmodel.cn/api/paas/v4` | false | `glm-4.6`、`glm-4.5`、`glm-4.5-air` |
| `custom` | 空（手填） | true | 空 |

备选：前端硬编码一份 → 否决（前后端漂移）。备选：只靠 `base_url` 反推、不设目录 → 否决（无法表达"是否支持思考等级"和兜底清单）。

### 2. provider 存储与历史兼容

给 `model_configs` 加可空 `provider` 列（Alembic 新迁移，接在 `e8f2a6c4b9d1` 之后）。

- 读取：`provider = row.provider or derive_provider(row.base_url)`；`derive_provider` 用预设 `base_url` 精确匹配，匹配不到为 `custom`。
- 保存：`provider` 为 `deepseek`/`glm` 时，服务端强制把 `base_url` 设为该预设地址（以服务端为准，忽略客户端传值）；`custom` 必须带 `base_url`；`provider` 缺省时按 `base_url` 反推。
- 历史配置：`provider` 为空也能正常读取，不需要回填；首次保存时写入。
- 换供应商但没给新 Key：拒绝保存（400），避免旧 Key 与新的 `base_url` 错配；给新 Key 即允许。

备选：完全不存 `provider`、永远反推 → 否决（用户显式选择"自定义"但地址恰好等于某个预设时会被误判，且审计不清晰）。

### 3. 测试连接的分支与兜底

`POST /api/admin/model-config/test` 增加可选 `provider`：有预设时用预设 `base_url`。

| 上游结果 | 行为 |
|---|---|
| `200` + 非空列表 | 用实时列表，`source="remote"` |
| `200` + 空列表 | 有内置清单则用清单，`source="preset"`；否则空列表 `source="remote"` |
| `401` / `403` | 返回 401「密钥无效或无权限」，不兜底 |
| `404` / `405` | 有内置清单则用清单，`source="preset"` |
| 网络错误 / `5xx` | 返回 502，不兜底 |

响应在现有 `{"models": [...]}` 基础上增加 `source`（向后兼容）。无论来源，都把最终列表写入 `model_options`，会话切换控件立即可用。

备选：只在 404 兜底 → 否决（200 空列表同样等于"拿不到模型"）。备选：网络失败也兜底 → 否决（无法判断 Key 是否有效，会把错 Key 伪装成成功）。

### 4. reasoning_effort 在 agent 侧收口

`GET /api/model-config/current` 增加 `supports_effort`（由 provider 推导）。agent 的 `merge()` 在 `supports_effort is False` 时强制 `reasoning_effort=None`，既盖住全局值，也盖住会话覆盖。

前端同时隐藏控件：`/settings` 的思考等级、聊天/简历页会话控件的思考等级，在 `supports_effort=false` 时不渲染；保存与 PATCH 发送空值。

备选：只在前端隐藏 → 否决（直接 PATCH 仍可把 `reasoning_effort` 发给 GLM，导致 400）。

### 5. 前端改动

- `api/model.js`：新增 `getModelProviders()`；`saveAdminModelConfig` / `testModelConnection` 带 `provider`。
- `stores/model.js`：保存 `providers`、当前 `provider`、`supportsEffort`（来自 `/options`）；`/options` 缺字段时按支持处理，保持兼容。
- `SettingsView.vue`：供应商下拉；选预设时 `base_url` 自动填且只读，选自定义可编辑；挂载时拉预设目录（失败则退化为手填，页面仍可用）；`reasoning_effort` 按 `supportsEffort` 显隐；测试连接 `source="preset"` 时显示"使用内置模型清单"提示。
- `SessionModelControls.vue`：`supportsEffort=false` 时不渲染思考等级下拉。

### 6. 迁移与部署顺序

1. Alembic 加 `provider` 可空列（无回填）。
2. 部署Hub Server（旧 Web Console 仍可用，字段只是多返回）。
3. 部署前端。
4. 回滚：先回前端，再 `alembic downgrade` 删除列；旧代码不读该列。

## Risks / Trade-offs

- **GLM 的 `/models` 支持情况未知** → 404/405 走内置清单，页面明确标注来源；内置清单集中在常量里，实测后可一处更新。
- **内置模型清单会过时** → 允许管理员随时重新拉取；来源标记让用户知道当前是兜底。
- **预设 `base_url` 变更** → 已保存配置的 `provider` 仍保留；下次保存会强制写成新预设地址（服务端为准）。
- **自定义供应商默认支持思考等级** → 若其对 `reasoning_effort` 报 400，由现有 502/错误透出；不新增自动探测。
- **配置缓存 5 秒 ×2 层**（既有）→ 切换供应商后最多约 10 秒才在聊天中生效；与现有"保存后生效"语义一致，不扩大范围。
- **新增一条只读接口** → 登录即可读，但不含 Key 与任何秘密，风险可接受。

- **测试/代理地址覆盖** → 预设地址是常量，验收需要把预设指向本地 mock；提供 `PROVIDER_PRESET_BASE_URLS`（JSON）在进程启动时覆盖，生产不设置即保持官方地址。

## Migration Plan

- 新 Alembic revision：`model_configs.provider TEXT NULL`，`down_revision = e8f2a6c4b9d1`。
- 不回填；读取路径兜底推导。部署顺序：迁移 → 后端 → 前端。
- 回滚：前端回退 → 后端回退 → `alembic downgrade`（丢列不影响旧代码）。

## Open Questions

- GLM 的实际模型 id 与 `/models` 可用性在实施时用真实 Key 验证；无论结果如何，规格与任务不变（有兜底）。
