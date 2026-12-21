# 变更 A：LLM 调用可靠性 + 租户配额设计

- 日期：2026-12-21
- 状态：待评审
- 范围：agent-hub 批次 1 的第一个变更（后续 B 可观测性、C 评测回归、D 反馈闭环依赖本变更产出的用量账本）

## 1. 意图与原因

agent-hub 当前模型调用是"一次请求直连供应商"：没有超时、重试、退避、熔断或备用模型，也没有任何租户级用量上限（只有工作区磁盘配额）。线上供应商出现 429 / 5xx / 网络抖动或流式中断时，整个运行直接失败；单个用户或工作区可以无限消耗模型 token 与费用。

本变更补齐两件事：

1. **调用可靠性**：超时、可重试错误指数退避重试、同供应商备用模型 fallback；
2. **租户配额**：按用户统计 token 与费用（日/月），超限前阻止新的模型调用；同时落一份逐模型调用的用量账本，供后续成本看板（变更 B）与评测（变更 C）复用。

## 2. 目标与非目标

### 目标

- 可重试错误（429、5xx、网络错误、超时）自动重试，带指数退避 + 抖动，可配置最大次数；
- 流式调用只在尚未向客户端输出任何正文/思考增量前重试；已输出后失败按原语义报错，不重放；
- 重试耗尽后可切换到备用模型列表，切换对客户端透明，客户端看到的是最终模型的输出；
- 非可重试错误（401/403、400 参数错误、tool_calls 解析失败）不重试、不 fallback；
- 每次模型调用记录用量到新表 `llm_usage`（用户、工作区、会话、运行、agent、供应商、模型、token、费用）；
- 支持按用户配置日/月 token 上限与费用上限（全局默认 + 按用户覆盖），超限返回明确的 429 `quota_exceeded`；运行中途超限则优雅终止并标记 `stop_reason="quota_exceeded"`；
- 计费单价可按 (provider, model) 配置，未配置时成本记 0，仅按 token 限额生效。

### 非目标

- 不做跨供应商 fallback（不同 base_url / api_key 的备用配置）；本变更 fallback 限定为**同一供应商、同一 API Key 下的模型列表**（如 `deepseek-chat` → `deepseek-reasoner`）；
- 不做严格分布式配额（并发运行允许软超限，见 §4.5）；
- 不做预算告警通知（供 B 的看板/指标使用）；
- 不改动现有会话模型切换 UI 的语义（session override 仍只覆盖主模型）。

## 3. 可选方案

### 3.1 可靠性放在哪一层

| 方案 | 说明 | 取舍 |
|---|---|---|
| A. 包装 `LLMGateway`（选中） | 新增 `ResilientGateway`，实现同一 `LLMGateway` 协议，内部持有主网关；`chat`/`stream_chat` 负责超时、重试、fallback | 不改 `LitellmGateway` / `OpenAICompatibleGateway` 内部；所有调用方（chat/stream/子 agent）自动获得能力；测试可用假网关注入 |
| B. 在 `LitellmGateway` 内逐处加 try/retry | 改动集中 | chat 与 stream 各写一遍，OpenAICompatibleGateway 还需重复，容易漂移 |
| C. 引入 tenacity / httpx-retry 一类库 | 声明少 | 新增依赖；流式首包前可重试语义仍需自定义；与"零新依赖"倾向不符 |

选择 A。

### 3.2 fallback 配置放哪

| 方案 | 说明 | 取舍 |
|---|---|---|
| A. 扩展 Hub Server 全局模型配置，加 `fallback_models: string[]`（选中） | 与现有主模型配置同一个管理页/API；运行时 `EffectiveConfig` 携带备用模型列表 | 复用现有加密 Key、preset 校验与配置缓存；跨供应商 fallback 留作后续 |
| B. 仅环境变量 `AGENT_FALLBACK_MODELS` | 改动最小 | 与现有"/settings 配置模型"体验割裂，管理员无法动态调整 |

选择 A：`model_configs` 新增 `fallback_models`（JSON 数组文本，默认空）；管理端点保存/校验（必须在当前 provider 的模型列表或 preset 内，去重且不含主模型）；`/api/model-config/options` 与 `current` 返回该列表；运行时合并进 `EffectiveConfig.fallback_models`。

### 3.3 配额数据来源

| 方案 | 说明 | 取舍 |
|---|---|---|
| A. 新建 `llm_usage` 账本表 + `usage_quotas` 表（选中） | 每次模型调用一行；配额查询按 (user_id, created_at) 聚合 | 支撑逐模型/逐供应商归因、fallback 计量、后续看板；需一次 Alembic 迁移 |
| B. 聚合现有 `agent_runs.metrics` | 不新建表 | 只有运行级汇总，没有逐调用模型归因；JSONB 聚合慢且难索引；失败运行计量不完整 |

选择 A。

## 4. 详细设计

### 4.1 配置项（`framework/config.py` Settings）

| 环境变量 | 默认 | 含义 |
|---|---|---|
| `AGENT_LLM_TIMEOUT_SECONDS` | 60 | 单次模型调用总超时（非流式）；流式为握手超时 + 空闲超时 |
| `AGENT_LLM_MAX_ATTEMPTS` | 3 | 单个模型的最大尝试次数（含首次） |
| `AGENT_LLM_BACKOFF_BASE_SECONDS` | 0.5 | 退避基数，第 n 次重试等待 `min(base * 2^(n-1), max) + jitter` |
| `AGENT_LLM_BACKOFF_MAX_SECONDS` | 8 | 退避上限 |
| `AGENT_LLM_FALLBACK_ENABLED` | true | 是否允许 fallback 到备用模型 |
| `AGENT_QUOTA_ENFORCEMENT_ENABLED` | true | 是否启用配额检查（关闭后仍记账） |

超时通过 litellm `timeout` 参数传入（流式用 `timeout` 控制连接/读等待），并由 `asyncio.wait_for` 兜底。

### 4.2 `ResilientGateway`

新文件 `agent-runtime/agent_runtime/framework/resilience.py`：

- `is_retryable(kind: str) -> bool`：需要扩展错误分类携带 HTTP 状态码 / 是否为瞬时错误。`LLMGatewayError` 增加可选属性 `status_code: int | None` 与 `retryable: bool`；litellm 适配器在归类时识别 `RateLimitError` / `InternalServerError` / `ServiceUnavailableError` / `Timeout` / 连接错误；`api` 类中 429/5xx 标为可重试，其余 `api` 与 `auth` 不可重试。
- `ResilientGateway(primary, fallback_models, settings)`：
  - `chat(messages, tools, config)`：按 `[config.model, *fallback_models]` 依次尝试；每个模型最多 `max_attempts` 次；可重试错误按指数退避 + 随机 jitter 重试（尊重上游 `retry_after`，有则取 `max(backoff, retry_after)` 且不超过上限）；不可重试错误直接抛出不进入下一个模型（auth 例外：同 key 换模型也无法解决，同样不 fallback）；所有模型耗尽后抛出最后一个错误。
  - `stream_chat(...)`：打开流并预取第一个事件（或首个非空正文/思考/结束事件）前，失败按上述逻辑重试/fallback；**一旦已向调用方 yield 过任何事件**，后续异常直接抛出，不重试、不 fallback，避免重复输出。若流尚未 yield 任何内容即结束，可视为可重试的一次失败。
  - 每次尝试记录日志与计数：`metrics.llm_retries`、`metrics.llm_fallbacks`（通过被包装网关返回的 `LLMResponse` 附加 `model`/`retries` 字段，或由运行时统计，见 §4.4）。
- `LLMResponse` 增加 `model: str` 字段（实际响应模型），`LLMConfig` 增加 `fallback_models: tuple[str, ...] = ()`。

注意：`LitellmGateway` 现有 `_open_completion_stream` 内部的"去掉 stream_options 重试一次"保留；外层 ResilientGateway 只在整次调用失败且未产出时重试。

### 4.3 模型配置扩展（Hub Server）

- `hub_server/models.py` `ModelConfig` 增加 `fallback_models: Mapped[str | None]`（JSON 文本）。
- `model_config.py`：保存/校验（list[str]，去重，不含主模型，最多 3 个；空列表存 null）；`public_view`/`current` 输出 `fallback_models: list[str]`。
- `model_config_admin.py`：管理员更新端点接受该字段；`/api/model-config/options` 返回。
- `agent-runtime/model_config.py`：`merge` 读取 `backend["fallback_models"]`，写入 `EffectiveConfig.fallback_models`；全局配置变更通过既有 Tool Bridge 5 秒缓存生效。
- 管理页 `/settings`：备用模型多选控件（可多选当前模型列表），前端提交 `fallback_models`。
- Alembic 迁移（hub-server）：add column。

### 4.4 用量账本与配额表（Agent Runtime）

新 Alembic 迁移（agent-runtime）：

```text
llm_usage
  id BIGSERIAL PK
  user_id TEXT NOT NULL              -- 来自 JWT
  workspace_id TEXT NOT NULL
  session_id TEXT NOT NULL
  run_id TEXT NOT NULL
  agent TEXT NOT NULL
  provider TEXT NOT NULL
  model TEXT NOT NULL                -- 实际响应模型（fallback 后为准）
  prompt_tokens INT NOT NULL DEFAULT 0
  completion_tokens INT NOT NULL DEFAULT 0
  cached_tokens INT NOT NULL DEFAULT 0
  cost_usd NUMERIC(14,6) NOT NULL DEFAULT 0
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
  INDEX (user_id, created_at)
  INDEX (workspace_id, created_at)
  INDEX (run_id)

usage_quotas
  id BIGSERIAL PK
  user_id TEXT NULL                  -- NULL = 全局默认；非 NULL = 该用户覆盖
  period TEXT NOT NULL               -- 'daily' | 'monthly'
  token_limit BIGINT NULL            -- NULL = 不限
  cost_limit_usd NUMERIC(14,6) NULL  -- NULL = 不限
  updated_at TIMESTAMPTZ NOT NULL
  UNIQUE (user_id, period)           -- 含 NULL 的唯一索引用 COALESCE 表达式或部分索引

llm_prices
  provider TEXT NOT NULL
  model TEXT NOT NULL
  input_per_1m NUMERIC(14,6) NOT NULL DEFAULT 0
  output_per_1m NUMERIC(14,6) NOT NULL DEFAULT 0
  cache_hit_per_1m NUMERIC(14,6) NULL   -- NULL 时缓存命中按 input 单价
  updated_at TIMESTAMPTZ NOT NULL
  PRIMARY KEY (provider, model)
```

- 用量写入：`app.py` 在运行结束（成功、失败、取消、quota 终止）时，从 `result.metrics` 的逐模型明细写 `llm_usage` 行；一次运行同一模型多次调用合并为一行（(run_id, model) 唯一约束可选）。
- 运行时逐模型明细：`model_node` 的 usage 累加除现有总量字段外，新增 `metrics["model_usage"] = {model: {prompt_tokens, completion_tokens, cached_tokens, calls}}`；`ai_message_from_response` 把 `response.model` 写入 `response_metadata["gateway_model"]`。
- 成本计算：按 `llm_prices` 对应用途；`cached_tokens` 来自现有 `cache_hit_tokens`（无则 0）。价格表缺失时 `cost_usd=0`。
- 配额读取：查询用户的当前日（UTC 自然日）/ 当前月（UTC 自然月）`llm_usage` 汇总 token（prompt+completion）与 cost；取该用户覆盖行，无则取全局默认行；均无限制则跳过。

### 4.5 配额执行点

- **运行前**：`app.py` 在创建 run 之前加载用户配额与当前周期已用量；若任一周期已超限 → HTTP 429，错误码 `quota_exceeded`，正文包含超限维度、上限、已用量与周期重置时间（ISO）。
- **运行中**：把剩余额度包装为 `QuotaGuard` 放进 `ctx.extra["quota_guard"]`。`model_node` 每次调模型前检查 `guard.allow()`；不允许则返回 `stop_reason="quota_exceeded"`、`reply="已达到用量配额上限，本次运行已终止。"`，不再调用模型；`finish` 事件照常发出并带 `stop_reason`。
- **软超限**：并发运行各自只检查运行前快照 + 本运行动态累计；同一用户并发运行可能少量超额（设计可接受，文档写明）。
- **失败运行**：已发生的模型调用用量必须写入账本（app 层在异常/取消路径同样落账）；无 usage 的调用记 0 token。

### 4.6 API

Agent Runtime（需登录 JWT）：

- `GET /api/usage/me`：当前用户今日/本月已用 token、cost_usd、限额与重置时间（供前端/后续看板使用）。
- 管理员（经 Hub Server 鉴权 `require_admin` 透传的现有模式需确认；当前 admin 路由在 Hub Server，Agent Runtime 端点通过调用 hub-server `/api/auth/me` 判断 `is_admin`）：
  - `GET /api/admin/quotas`：全局默认 + 用户覆盖列表；
  - `PUT /api/admin/quotas/global`、`PUT /api/admin/quotas/users/{user_id}`：设置 period 的 token/cost 上限；null 表示不限；
  - `GET /api/admin/prices`、`PUT /api/admin/prices`：按 (provider, model) 设置单价；
  - `GET /api/admin/usage/summary?from=&to=&group_by=user|workspace|agent|model`：返回聚合（为 B 看板打底，本变更先提供基础实现）。

管理页面：在现有 `/settings`（管理员）增加"配额与计费"区：全局默认、用户覆盖、模型单价；模型配置区增加备用模型多选。

### 4.7 错误码与状态码

- 配额超限：429，`{"detail": {"code": "quota_exceeded", ...}}`（沿用现有 `_http_error` 结构）。
- 重试/fallback 全部耗尽：沿用现有 `LLMGatewayError` 映射；新增 `timeout` kind 映射 504（`api`/`network` 维持现有映射）。
- 停止原因新增 `quota_exceeded`（`FinishEvent.stop_reason` 枚举、前端展示文案"配额超限"）。

## 5. 测试

- `tests/test_llm_resilience.py`：假网关模拟 429/500/超时 → 重试次数与退避（注入 sleep mock）；401/400 不重试；主模型耗尽后 fallback 到备用模型；流式在首事件前失败重试成功、首事件后失败不重试；所有模型失败抛出原错误；超时触发。
- `tests/test_llm_quota.py`：配额表读取优先级（用户覆盖 > 全局 > 不限）；运行前超限 429；运行中达到上限终止并 `stop_reason=quota_exceeded`；账本写入字段与费用计算；失败/取消运行落账。
- `tests/test_model_config_fallback.py`：Hub Server 保存/校验 fallback_models、options/current 输出、Agent Runtime 合并。
- Alembic 迁移升级/降级各跑一次。
- 现有 `tests/test_agent_*.py` 回归通过（默认配置下行为不变：重试开启但正常路径零额外请求；配额默认不限）。

## 6. 默认值与取舍（已按推荐设定，可推翻）

- 配额按**用户**归属（跨工作区累计），工作区维度在 `llm_usage` 中保留字段供 B 聚合；
- fallback 仅同供应商同 Key 的模型列表，最多 3 个；
- 默认不限配额（避免升级后误伤现有用户），管理员在设置页显式开启；
- 默认重试 3 次、超时 60s、退避 0.5s 起、上限 8s；
- 不新增第三方依赖（纯 asyncio + 现有 litellm/openai 异常类型）。

## 7. 留给实现者决定

- `LLMGatewayError` 是否携带 `retry_after` 的解析细节（从异常响应头取秒数）；
- `llm_usage` 是每次模型调用一行还是按 (run_id, model) 合并（测试覆盖任一选择即可）；
- 管理页配额表单的具体布局（沿用现有设置页风格）；
- `/api/admin/usage/summary` 聚合 SQL 的索引优化细节。
