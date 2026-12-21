# LLM 可靠性与租户配额 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 agent-hub 的模型调用增加超时/重试/备用模型 fallback，并引入用户级 token/费用配额与逐模型用量账本。

**Architecture:** 新增 `ResilientGateway` 包装现有 `LLMGateway`（不修改两个真实网关的重试逻辑，只补充错误元数据与响应模型名）；Hub Server 模型配置增加 `fallback_models`；Agent Runtime 新增 `llm_usage` / `usage_quotas` / `llm_prices` 三张表与 `quota.py` 服务；应用层在运行前后做配额检查与记账，运行时通过 `ctx.extra["quota_guard"]` 在每次模型调用前拦截。

**Tech Stack:** Python 3.14, FastAPI, SQLAlchemy async, Alembic, PostgreSQL, LangGraph, pytest, Vue 3。

**Spec:** `docs/superpowers/specs/2026-12-21-llm-reliability-and-quota-design.md`

## Global Constraints

- 不新增第三方依赖；仅用标准库 asyncio/random 与现有 litellm/openai。
- 现有 `LLMGatewayError.kind` 语义保持不变（`auth` / `network` / `api`）；新增 `timeout` kind（映射 HTTP 504），`rate limit`/`5xx` 仍为 `api`，通过新属性 `retryable` 区分。
- 默认配置下正常路径行为不变：默认重试 3 次但成功不重试；默认配额不限；`LLM_GATEWAY` 注入网关路径保持直接返回不包装（现有测试依赖）。
- 所有新用户可见文案用中文；数据库迁移同时提供 upgrade 与 downgrade。
- 现有测试必须全部通过（`uv run pytest`）。
- 每个任务结束提交一次 git commit。

## Review Focus

- 流式调用在已经向前端输出正文后才失败：不能重试/fallback，不能重复输出 token，应抛原错误。
- 备用模型与主模型不同名时：响应/用量归因必须用实际响应的模型；`LLMConfig.model` 不能被原地修改影响后续调用。
- `fallback_models` 包含主模型自身、重复项、非字符串、超过 3 个、或换供应商后旧列表残留：保存时应拒绝或清洗，不能让运行时无限循环或调用错误模型。
- 配额恰好等于上限（remaining == 0）应视为超限；`period` 时间边界用 UTC 自然日/自然月，跨零点/跨月必须正确切换。
- 一次运行在调用模型后抛异常/被取消：已产生的 usage 仍要落账，且不能因记账失败掩盖原始异常。

---

### Task 1: 网关错误元数据与响应模型字段

**Files:**
- Modify: `agent-runtime/agent_runtime/framework/llm.py`
- Test: `tests/test_llm_resilience.py`（新建）

**Interfaces:**
- Produces:
  - `LLMGatewayError(kind: str, message: str, *, status_code: int | None = None, retryable: bool | None = None, retry_after: float | None = None)`；属性 `status_code` / `retryable` / `retry_after`。
  - `LLMConfig` 新增字段：`fallback_models: tuple[str, ...] = ()`、`timeout_s: float | None = None`。
  - `LLMResponse` 新增字段：`model: str = ""`、`attempts: int = 1`、`fallback_index: int = 0`。
  - 辅助函数 `_status_code_of(exc: BaseException) -> int | None`、`_retry_after_of(exc: BaseException) -> float | None`、`is_retryable_status(status: int | None) -> bool`（集合 `{408, 409, 425, 429, 500, 502, 503, 504}`）。

- [ ] **Step 1: 写失败测试**：覆盖
  - `LLMGatewayError("api", "x", status_code=429).retryable is True`、`status_code=400` 为 False、`"auth"` 为 False、`"network"` 为 True、`"timeout"` 为 True；
  - 显式 `retryable=False` 覆盖默认；
  - `LitellmGateway.chat` 抛 `litellm.RateLimitError` 时 `kind=="api"` 且 `status_code==429`、`retryable is True`；抛 `AuthenticationError` 时 `retryable is False`；
  - `OpenAICompatibleGateway.chat` 抛 `openai.RateLimitError` 时同样带 `status_code=429`；
  - 正常响应时 `LLMResponse.model == 上游响应 model`（litellm 与 openai 两个网关各一条）。
- [ ] **Step 2: 运行测试确认失败**：`uv run pytest tests/test_llm_resilience.py -v`
- [ ] **Step 3: 实现**：在 `llm.py` 增加字段与辅助函数；两个网关构造 `LLMGatewayError` 时传入 `status_code=...` / `retry_after=...`；解析错误（无 choices、tool_calls 非法、流式参数非法）显式传 `retryable=False`；响应解析时读取 `getattr(response, "model", "") or model`；流式结束的 `LLMResponse(model=model)`。`_litellm_error_kind` 保持既有 kind 映射（Timeout→network、RateLimitError→api），仅补充状态码提取。
- [ ] **Step 4: 运行测试**：`uv run pytest tests/test_llm_resilience.py tests/test_agent_framework_llm.py -v` 全 PASS。
- [ ] **Step 5: Commit**：`git add agent-runtime/agent_runtime/framework/llm.py tests/test_llm_resilience.py && git commit -m "feat(llm): expose retry metadata and response model"`

### Task 2: ResilientGateway 非流式重试 / 超时 / fallback

**Files:**
- Create: `agent-runtime/agent_runtime/framework/resilience.py`
- Test: `tests/test_llm_resilience.py`（追加）

**Interfaces:**
- Consumes: Task 1 的 `LLMGatewayError`、`LLMConfig`、`LLMResponse`。
- Produces: `ResilientGateway(inner: LLMGateway, *, timeout_s: float = 60.0, max_attempts: int = 3, backoff_base_s: float = 0.5, backoff_max_s: float = 8.0, fallback_enabled: bool = True, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, rng: Callable[[], float] = random.random)`，实现 `chat` 与 `stream_chat`。

- [ ] **Step 1: 写失败测试**（使用脚本化假网关与记录延迟的 `sleep`）：
  - 429（retryable api）首次失败、第二次成功 → 调用 2 次，返回结果 `attempts == 2`；
  - 401（auth，不可重试）→ 只调用 1 次并原样抛出，不触发 fallback；
  - 主模型 3 次 503 后耗尽 → 切到 `config.fallback_models[0]`（`dataclasses.replace` 仅改 model，原 config 不被修改），返回 `fallback_index == 1` 且 `model` 为备用模型名；
  - 延迟计算：`backoff = min(backoff_base_s * 2 ** (attempt-1), backoff_max_s)`，jitter 注入为固定 0 时等待序列 `[0.5, 1.0]`；异常带 `retry_after=2.0` 时等待 `2.0`；
  - `inner.chat` 挂起超时（`timeout_s=0.05`）→ 按可重试的 `LLMGatewayError("timeout", ...)` 处理并重试；全部耗尽后对外抛出 `kind == "timeout"`；
  - 不可重试的解析错误（`retryable=False`）不重试、不 fallback。
- [ ] **Step 2: 运行确认失败**：`uv run pytest tests/test_llm_resilience.py -v`
- [ ] **Step 3: 实现 `resilience.py`**：`_candidate_configs(config)` 过滤 `m == config.model` 与重复项、受 `fallback_enabled` 控制；`chat` 双层循环（models × attempts），每次 `asyncio.wait_for(self._inner.chat(...), timeout=self._timeout_s)`，捕获 `TimeoutError` 转为 `LLMGatewayError("timeout", ..., retryable=True)`；返回 `dataclasses.replace(response, model=response.model or candidate.model, attempts=attempt, fallback_index=index)`。
- [ ] **Step 4: 运行测试**：`uv run pytest tests/test_llm_resilience.py -v` PASS。
- [ ] **Step 5: Commit**。

### Task 3: ResilientGateway 流式语义

**Files:**
- Modify: `agent-runtime/agent_runtime/framework/resilience.py`
- Test: `tests/test_llm_resilience.py`（追加）

**Interfaces:**
- Consumes: Task 2 的 `ResilientGateway`。
- Produces: `stream_chat(messages, tools, config) -> AsyncIterator[LLMStreamEvent]` 的完整重试语义。

- [ ] **Step 1: 写失败测试**：
  - 流在产出任何事件前抛 503 → 重试/fallback 后成功，调用方只看到最终模型的事件；
  - 流已 yield 一段 `text` 后抛 `LLMGatewayError("network", ...)` → 不重试、不 fallback，异常直接冒泡，已输出的增量不重复；
  - 流在首事件前挂起超时 → 按 timeout 重试；
  - 成功结束时最终 `LLMStreamEvent.response` 带 `model`、`attempts`、`fallback_index`；底层迭代器在失败重试前被 `aclose()`（若存在）。
- [ ] **Step 2: 运行确认失败**。
- [ ] **Step 3: 实现**：在 `stream_chat` 中使用同样双层循环；对每个候选创建 `iterator = self._inner.stream_chat(...).__aiter__()`；用一个 `yielded = False` 标志跟踪是否已经向调用方产出过事件；对每次 `__anext__` 用 `asyncio.wait_for(..., timeout_s)`；捕获异常：`yielded` 为 False 且可重试 → 关闭迭代器后进入重试/下一个候选；否则直接抛出。消费到 `event.response` 时用 `replace` 写入 `model=response.model or candidate.model`、`attempts`、`fallback_index`。无任何事件且流正常结束时视为失败并按不可重试处理（保留现有语义，防止静默空回复掩盖问题：抛 `LLMGatewayError("api", "模型流式调用没有返回任何内容")`）。
- [ ] **Step 4: 运行测试**：`uv run pytest tests/test_llm_resilience.py -v` PASS。
- [ ] **Step 5: Commit**。

### Task 4: Settings 新增可靠性配置

**Files:**
- Modify: `agent-runtime/agent_runtime/framework/config.py`
- Test: `tests/test_llm_resilience.py`（追加）

**Interfaces:**
- Produces `Settings` 新字段：`llm_timeout_seconds: float = 60.0`、`llm_max_attempts: int = 3`、`llm_backoff_base_seconds: float = 0.5`、`llm_backoff_max_seconds: float = 8.0`、`llm_fallback_enabled: bool = True`、`quota_enforcement_enabled: bool = True`；对应环境变量 `AGENT_LLM_TIMEOUT_SECONDS`、`AGENT_LLM_MAX_ATTEMPTS`、`AGENT_LLM_BACKOFF_BASE_SECONDS`、`AGENT_LLM_BACKOFF_MAX_SECONDS`、`AGENT_LLM_FALLBACK_ENABLED`、`AGENT_QUOTA_ENFORCEMENT_ENABLED`。

- [ ] **Step 1: 写测试**：默认值断言；monkeypatch 六个环境变量后 `Settings.from_env()` 返回对应值；非法值（`AGENT_LLM_MAX_ATTEMPTS=0`、非布尔）抛 `ConfigError`。
- [ ] **Step 2: 运行确认失败**。
- [ ] **Step 3: 实现字段与 `from_env` 解析**（timeout/backoff 用 `_env_float(minimum=0.0)`；`max_attempts` 用 `_env_int(minimum=1, maximum=10)`；布尔用 `_env_bool`）。
- [ ] **Step 4: 运行测试**：`uv run pytest tests/test_llm_resilience.py tests/test_agent_framework_config.py -v` PASS。
- [ ] **Step 5: Commit**。

### Task 5: Hub Server `fallback_models` 配置与 Runtime 合并

**Files:**
- Modify: `hub-server/hub_server/models.py`、`hub-server/hub_server/model_config.py`、`hub-server/hub_server/model_config_admin.py`
- Create: `hub-server/hub_server/alembic/versions/a1b2c3d4e5f7_add_model_config_fallback_models.py`
- Modify: `agent-runtime/agent_runtime/model_config.py`、`agent-runtime/agent_runtime/app.py` 的 `_gateway_for`（仅传 config 字段）
- Test: `tests/test_model_config_fallback.py`（新建）

**Interfaces:**
- Hub Server：
  - `parse_fallback_models(value: Any, primary_model: str) -> list[str]`：接受 `None`/`""` → `[]`；接受 `list` 或 JSON 字符串；每项须为非空字符串；去重并排除 `primary_model`；超过 3 个抛 `invalid_request("fallback_models 最多 3 个")`；非 list 抛 `invalid_request`。
  - `save_config(..., fallback_models: Any = None)` 保存为 `ModelConfig.fallback_models`（JSON 文本或 NULL）。
  - `resolve_effective` 与 `public_view` 返回 `fallback_models: list[str]`（解析失败返回 `[]`）。
  - `POST /api/admin/model-config` 接受 `fallback_models` 并传给 `save_config`。
  - `GET /api/model-config/options` 返回 `fallback_models`（当前全局列表）。
- Agent Runtime：
  - `EffectiveConfig` 新增 `fallback_models: tuple[str, ...] = ()`；`merge` 读取 `backend.get("fallback_models")` 清洗为 tuple；`_gateway_for` 构造 `LLMConfig(..., fallback_models=effective.fallback_models)`。
- Migration `a1b2c3d4e5f7` down_revision `162a9f6ddc9a`：`op.add_column("model_configs", sa.Column("fallback_models", sa.Text(), nullable=True))`；downgrade drop。

- [ ] **Step 1: 写测试**（使用 `database_url` fixture 与现有 admin model-config 测试写法）：保存含 fallback 的配置后 `GET /api/model-config/current` 与 `GET /api/admin/model-config` 返回列表；重复/主模型被剔除；4 个报 400；`merge()` 正确合并且有主模型覆盖时 fallback 列表保留；Alembic upgrade/downgrade 测试按现有迁移测试模式（`empty_database_url` 升级到 `162a9f6ddc9a` 再 head 再降回）。
- [ ] **Step 2: 运行确认失败**。
- [ ] **Step 3: 实现**（注意 `public_view` 无配置分支也加 `"fallback_models": []`；`resolve_effective` 的 db 与 env 两个分支都加；`options` 的未配置分支也加 `"fallback_models": []`）。
- [ ] **Step 4: 运行测试**：`uv run pytest tests/test_model_config_fallback.py tests/test_agent_model_config.py -v` PASS。
- [ ] **Step 5: Commit**。

### Task 6: 用量/配额/价格表与配额服务

**Files:**
- Modify: `agent-runtime/agent_runtime/models.py`
- Create: `agent-runtime/agent_runtime/quota.py`
- Create: `agent-runtime/agent_runtime/alembic/versions/a2b3c4d5e6f7_add_usage_quota_tables.py`（down_revision `d7e8f9a0b1c2`）
- Test: `tests/test_llm_quota.py`（新建）

**Interfaces:**
- ORM（`models.py`）：
  - `LlmUsage` 表 `llm_usage`：`id BigInteger Identity PK`、`user_id Text`、`workspace_id Text`、`session_id Text`、`run_id Text`、`agent Text`、`provider Text`、`model Text`、`prompt_tokens Integer default 0`、`completion_tokens Integer default 0`、`cached_tokens Integer default 0`、`cost_usd Numeric(14,6) default 0`、`created_at DateTime(timezone=True) server_default now()`；索引 `ix_llm_usage_user_created (user_id, created_at)`、`ix_llm_usage_workspace_created (workspace_id, created_at)`、`ix_llm_usage_run_id (run_id)`。
  - `UsageQuota` 表 `usage_quotas`：`id BigInteger Identity PK`、`user_id Text nullable`、`period Text`（`daily`/`monthly`）、`token_limit BigInteger nullable`、`cost_limit_usd Numeric(14,6) nullable`、`updated_at`；唯一索引 `uq_usage_quotas_user_period` 使用 `func.coalesce(user_id, '')` + `period`（全局默认 `user_id IS NULL`）。
  - `LlmPrice` 表 `llm_prices`：复合 PK `(provider, model)`、`input_per_1m Numeric(14,6) default 0`、`output_per_1m Numeric(14,6) default 0`、`cache_hit_per_1m Numeric(14,6) nullable`、`updated_at`。
- 服务（`quota.py`）：
  - `period_bounds(now: dt.datetime) -> dict[str, tuple[dt.datetime, dt.datetime]]`：UTC 自然日 `[当日0点, 次日0点)` 与自然月 `[当月1日0点, 下月1日0点)`。
  - `@dataclass UsageSnapshot`: `daily_tokens_used/monthly_tokens_used/daily_cost_used/monthly_cost_used/token_limit daily/monthly/cost_limit daily/monthly`。
  - `async def load_quota_snapshot(session, user_id: str, now: dt.datetime | None = None) -> UsageSnapshot`：按用户覆盖否则全局默认取 limit；聚合 `llm_usage` 当前日/月已用量（`func.coalesce(func.sum(...), 0)`）。
  - `class QuotaExceeded(Exception)`：属性 `snapshot`、`dimension`、`limit`、`used`、`resets_at`；`message` 中文说明。
  - `async def enforce_quota(session, user_id: str, now: dt.datetime | None = None) -> UsageSnapshot`：任一周期 `used >= limit`（limit 非 None）抛 `QuotaExceeded`。
  - `async def record_usage(session, *, user_id, workspace_id, session_id, run_id, agent, rows: list[dict], now=None) -> list[LlmUsage]`：`rows` 每项 `{provider, model, prompt_tokens, completion_tokens, cached_tokens}`；查 `llm_prices` 计算 `cost_usd`（`cached_tokens` 用 `cache_hit_per_1m` 缺失时按 input 单价；`prompt_tokens` 含缓存 token 的情况下按（prompt - cached）input + cached cache_hit 计算，若 prompt < cached 则全部按 input）；写入后 commit。
  - `async def set_quota(session, user_id: str | None, period: str, token_limit: int | None, cost_limit: float | None) -> UsageQuota`；`async def list_quotas(session) -> list[dict]`；`async def set_price(session, provider, model, input_per_1m, output_per_1m, cache_hit_per_1m) -> LlmPrice`；`async def list_prices(session) -> list[dict]`；`async def usage_summary(session, start, end, group_by) -> list[dict]`（group_by ∈ user/workspace/agent/model，返回 `{group, prompt_tokens, completion_tokens, cost_usd}`）。
- Migration 创建三表与索引/约束，downgrade 反向删除。

- [ ] **Step 1: 写测试**：用 `agent_database_url` fixture 直接调服务函数（不经过 HTTP）：
  - 空库 `load_quota_snapshot` 全 0/limit None；写入 usage 后日/月聚合正确；跨日记录只进对应周期；
  - 配额优先级：用户覆盖 > 全局默认；`token_limit=0` 或 `used == limit` 时 `enforce_quota` 抛 `QuotaExceeded`（含 `dimension`、`resets_at`）；
  - `record_usage` 费用计算：input=10 元/1M、output=20 元/1M、cache_hit=1 元/1M，prompt=1000/cached=200/completion=500 → `cost = (800*10 + 200*1 + 500*20)/1e6 = 0.0182`；无价格时 0；
  - `set_quota` upsert（同 user+period 更新不新增）；`usage_summary` 按 model/user 聚合正确；
  - 迁移 upgrade → downgrade → upgrade 可重复。
- [ ] **Step 2: 运行确认失败**。
- [ ] **Step 3: 实现 ORM、服务与迁移**。
- [ ] **Step 4: 运行测试**：`uv run pytest tests/test_llm_quota.py -v` PASS。
- [ ] **Step 5: Commit**。

### Task 7: 运行时 QuotaGuard 与逐模型用量指标

**Files:**
- Create: `agent-runtime/agent_runtime/framework/quota.py`
- Modify: `agent-runtime/agent_runtime/framework/models.py`（`StopReason` 加 `"quota_exceeded"`）
- Modify: `agent-runtime/agent_runtime/framework/agent.py`（`_accumulate_message`、`model_node`）
- Modify: `agent-runtime/agent_runtime/framework/llm_adapter.py`（`response_metadata["gateway_model"] = response.model`）
- Test: `tests/test_llm_quota.py`（追加运行时测试，使用 `AgentSpec` + `FakeGateway` 或直接调 `run`）

**Interfaces:**
- `framework/quota.py`：
  - `@dataclass QuotaGuard`: `daily_remaining_tokens: int | None`、`monthly_remaining_tokens: int | None`、`daily_remaining_cost: float | None`、`monthly_remaining_cost: float | None`、`prices: dict[tuple[str, str], tuple[float, float, float | None]]`、`daily_used: int = 0`、`monthly_used: int = 0`、`daily_cost: float = 0.0`、`monthly_cost: float = 0.0`；`exceeded() -> bool`（任一剩余 `<= 0` 当 limit 非 None 时）；`consume(model: str, provider: str, usage: dict | None) -> None` 累加 token 与成本；`as_dict()/from_snapshot()` 由 app 构造。
- `agent.py`：
  - `AgentGraphState` 无需新字段；`model_node` 在调用模型前：
    ```python
    guard = (runtime.ctx.extra or {}).get("quota_guard")
    if guard is not None and guard.exceeded():
        return {"stop_reason": "quota_exceeded", "reply": QUOTA_CAP_TEXT, "pending_tool_calls": []}
    ```
    常量 `QUOTA_CAP_TEXT = "已达到用量配额上限，本次运行已终止。"`
  - `model_node` 模型返回后（在累计 metrics 之后）调用 `guard.consume(model_name, provider, usage)`；`model_name` 从 `message.response_metadata.get("gateway_model") or runtime.config.model`。
  - `_accumulate_message(metrics, message)` 额外维护 `metrics["model_usage"] = {model: {"prompt_tokens", "completion_tokens", "cached_tokens", "calls"}}`，使用 `gateway_usage` 的 `prompt_tokens`/`completion_tokens`/`cache_hit_tokens`。
  - `finish_node` / 事件：`stop_reason` 为 `quota_exceeded` 时照常 finish（`FinishEvent.stop_reason` 字面量已扩展）。
- `llm_adapter.py` `ai_message_from_response`：把 `response.model` 写入 `response_metadata["gateway_model"]`（保留已有字段）。

- [ ] **Step 1: 写测试**：
  - `QuotaGuard` 单测：limit 为 None 永不超限；remaining==0 即超限；consume 按价格计算成本并扣减剩余（跨过 0 后 exceeded 为 True）；
  - 图运行：设置 `ctx.extra["quota_guard"]` 且剩余 token=0 → `run` 不调用模型（FakeGateway.seen 为空），`result.stop_reason == "quota_exceeded"` 且 `result.reply == QUOTA_CAP_TEXT`；
  - 剩余 token=100，首轮模型返回 usage 200 → 第一次调用发生，若还有 tool_calls 后续 `model_node` 再次进入时终止；
  - 正常运行 `result.metrics["model_usage"]` 包含实际模型与 token 汇总（用 FakeGateway 返回带 model 的 LLMResponse）。
- [ ] **Step 2: 运行确认失败**。
- [ ] **Step 3: 实现**（`LLMGatewayChatModel` 需要能拿到 `response.model`；`FakeGateway` 返回的 `LLMResponse(model="")` 时回退到 `config.model`，测试注入模型名用 `gateway_model` 元数据由 adapter 写入）。
- [ ] **Step 4: 运行测试**：`uv run pytest tests/test_llm_quota.py tests/test_agent_framework_runtime.py -v` PASS。
- [ ] **Step 5: Commit**。

### Task 8: 应用层接线、配额 API 与错误映射

**Files:**
- Modify: `agent-runtime/agent_runtime/app.py`
- Modify: `agent-runtime/agent_runtime/framework/agent.py` （如需要把新 stop_reason 加入可运行列表）
- Test: `tests/test_llm_quota.py`（追加 API 测试）

**Interfaces:**
- `_gateway_for`：生产路径返回 `ResilientGateway(LitellmGateway(), timeout_s=settings.llm_timeout_seconds, max_attempts=settings.llm_max_attempts, backoff_base_s=settings.llm_backoff_base_seconds, backoff_max_s=settings.llm_backoff_max_seconds, fallback_enabled=settings.llm_fallback_enabled)`；`LLMConfig` 带 `fallback_models=effective.fallback_models`。注入网关（`app.config["LLM_GATEWAY"]`）保持原样不包装。
- `_run_agent_turn`：
  - 在 `run_store.start` 之前，若 `settings.quota_enforcement_enabled`：`snapshot = await enforce_quota(session, user["id"])`，捕获 `QuotaExceeded` 抛 `HTTPException(429, detail={"code": "quota_exceeded", "message": str(exc), "dimension": ..., "limit": ..., "used": ..., "resets_at": ISO})`；
  - 用 snapshot 构造 `QuotaGuard` 放入 `ctx.extra["quota_guard"]`（`prices` 从 `list_prices(session)` 转换）；
  - 运行结束后（`_finish_run_with_diagnostics` 之后）与异常/取消路径：根据 `result.metrics["model_usage"]` 或已累计 metrics 调 `record_usage(...)`；记账异常只记日志不覆盖原异常；
  - 审批暂停 `AgentInterrupted` 路径也要把已发生用量落账（使用 metrics 从 state 或事件；若无则跳过）。
- 错误映射：`LLMGatewayError.kind == "timeout"` → 504，detail `code="llm_timeout"`、message "AI 服务响应超时，请稍后再试"；其余保持 502。
- 新端点（JWT 登录用户）：
  - `GET /api/usage/me` → `{daily: {tokens_used, cost_used, token_limit, cost_limit, resets_at}, monthly: {...}}`；
  - `GET /api/admin/quotas`、`PUT /api/admin/quotas/global`、`PUT /api/admin/quotas/users/{user_id}`（管理员令牌校验复用 `app` 内已有 `verify_user`/admin 检查方式：`user.get("is_admin")` 或调用 Hub Server `/api/auth/me` 返回字段；若现有 user dict 没有 admin 字段，需确认 hub_server `/api/auth/me` 是否返回 `is_admin`/`role`，沿用现有 admin 端点判断方式）；
  - `GET /api/admin/prices`、`PUT /api/admin/prices`；
  - `GET /api/admin/usage/summary?from=&to=&group_by=`。
  - Pydantic 请求体校验：period 仅 `daily`/`monthly`；limit 为非负整数/非负数或 null；单价非负。
- 现有 `GET /api/agents/{name}/chat/{session_id}/usage` 输出保持兼容。

- [ ] **Step 1: 写测试**（使用 `agent_app` fixture；注意 `agent_app` 注入 FakeGateway，所以用 `create_app` 新实例或直接测服务；对生产网关包装可用 monkeypatch `app.config` 无注入的场景，或单测 `_gateway_for` 逻辑）：
  - 用户配额超限时 `POST /api/agents/chat` 返回 429，detail.code == "quota_exceeded"；SSE 端点返回 error 事件 code `quota_exceeded`；
  - 成功运行后 `llm_usage` 有记录、`GET /api/usage/me` 显示已用量；
  - 管理员设置全局/用户配额后普通用户 `GET /api/usage/me` limit 正确；非管理员访问 admin 端点 403；
  - 运行中配额耗尽（先设 small quota，脚本两轮 tool call）→ 最终响应/事件带 `stop_reason == "quota_exceeded"` 且不再调用模型；
  - 网关超时异常映射 504（直接调用异常 handler 或 monkeypatch）。
- [ ] **Step 2: 运行确认失败**。
- [ ] **Step 3: 实现**。
- [ ] **Step 4: 运行测试**：`uv run pytest tests/test_llm_quota.py tests/test_agent_framework_api.py -v` PASS。
- [ ] **Step 5: Commit**。

### Task 9: 前端设置页与展示

**Files:**
- Modify: `web-console/src/views/SettingsView.vue`（模型配置区增加「备用模型」多选；管理员配额与计费区）
- Modify: 对话页面展示 `stop_reason: quota_exceeded` 的提示（定位现有 stop_reason 文案映射，沿用样式）
- Test: `cd web-console && npm run build`（或项目现有 lint/build 脚本）

**Interfaces:**
- 模型配置提交 payload 增加 `fallback_models: string[]`；读取 `GET /api/admin/model-config` 回填。
- 管理页新增调用 `/api/admin/quotas*`、`/api/admin/prices`、`/api/admin/usage/summary`（如果前端无统一 admin 调用封装，沿用现有 `SettingsView` 的 fetch/axios 方式）。
- 普通用户展示 `/api/usage/me` 当前用量（可放在设置页或个人区域）。

- [ ] **Step 1: 实现前端改动**（参照现有 SettingsView 结构与样式）。
- [ ] **Step 2: 运行构建/类型检查**：`cd web-console && npm run build` PASS。
- [ ] **Step 3: Commit**。

### Task 10: 回归与文档

**Files:**
- Modify: `docs/agent-framework.md`（§3.0/§8 补充重试、fallback、配额与用量 API 说明）
- Modify: `docs/api-reference.md`（新增端点）
- Modify: `deploy/.env.example`（新增环境变量）
- Test: 全量测试

- [ ] **Step 1: 更新文档与环境变量示例**。
- [ ] **Step 2: 运行全量测试**：`uv run pytest -q` 全 PASS；`cd web-console && npm run build` PASS。
- [ ] **Step 3: Commit**。
