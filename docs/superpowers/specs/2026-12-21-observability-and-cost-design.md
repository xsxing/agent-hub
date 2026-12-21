# 变更 B：可观测性（Tracing / Metrics）与成本看板设计

- 日期：2026-12-21
- 状态：待评审
- 依赖：变更 A 的 `llm_usage` / `llm_prices` 账本与 `ResilientGateway`

## 1. 意图与原因

变更 A 让用量可归因到 (user, workspace, agent, model)，并能按用户限额。但平台侧仍缺：

- 一次运行内部「run → model call → tool call → sandbox」的耗时与失败链路不可追踪；
- 没有面向运维的指标端点（错误率、工具失败率、审批率、loop_cap、重试/fallback 次数、P95 延迟）；
- 成本只有按用户的用量接口，没有管理看板（按时间、模型、agent、工作区聚合）；
- 模型/工具失败只能翻日志。

本变更补齐：可选 OpenTelemetry 链路追踪、Prometheus 指标端点、数据库驱动的管理概览 API 与 Web Console 看板。

## 2. 目标与非目标

### 目标

- 可选 OTLP/HTTP 导出（`AGENT_OTEL_ENABLED` + `AGENT_OTEL_EXPORTER_OTLP_ENDPOINT`）；未启用时所有追踪调用为 no-op，零额外开销与依赖失败；
- 对 agent 运行、模型调用（含重试/fallback 属性）、工具执行、审批等待建立 span，属性包含 `run_id`、`session_id`、`agent`、`provider`、`model`、`tool`、`ok`、`tokens`、`duration_ms`（不包含 prompt 正文、API Key、token）；
- 提供 Prometheus 文本指标端点 `GET /metrics`（agent-runtime 内部端口，不经 gateway 暴露），包含：
  - `agent_runs_total{agent,stop_reason}`
  - `agent_run_duration_seconds{agent}`（histogram）
  - `llm_calls_total{provider,model,outcome}`
  - `llm_call_duration_seconds{provider,model}`（histogram）
  - `llm_retries_total{provider,model}` / `llm_fallbacks_total{provider,model}`
  - `tool_calls_total{tool,ok}` / `tool_call_duration_seconds{tool}`（histogram）
  - `approvals_total{decision}`
  - `tokens_total{provider,model,kind=prompt|completion|cached}`
- `ResilientGateway` 把 `attempts` / `fallback_index` 透传到响应元数据与运行指标（`metrics.llm_retries` / `metrics.llm_fallbacks`），供指标与运行详情使用；
- 管理 API（复用变更 A 的 `get_admin_user`）：
  - `GET /api/admin/observability/overview?from=&to=`：运行数/成功失败/取消/配额终止、平均与 P95 延迟、token 与费用总量、工具失败率、审批通过/拒绝数、重试与 fallback 次数；
  - `GET /api/admin/usage/timeseries?from=&to=&interval=day&group_by=model|agent|user`：按天（UTC）分桶的 token/费用/调用次数；
  - `GET /api/admin/observability/tools?from=&to=`：按工具的成功/失败次数与平均耗时（从 `agent_events` 的 `tool_result` 事件聚合）。
- Web Console 新增管理员「观测与成本」页 `/observability`：
  - 顶部指标卡（运行数、错误率、平均延迟、token、费用、工具失败率）；
  - 按天趋势图（SVG 折线/柱状，不引入新图表依赖）；
  - 模型/agent/用户成本表、工具失败表；
  - 时间范围选择（近 7/30 天）。

### 非目标

- 不强制部署 Prometheus/Grafana/Jaeger；仅提供标准端点与可选 OTLP 导出；
- 不做日志聚合平台；
- 不做客户端 RUM / 前端性能监控；
- 不做 span 级采样策略配置（默认全量，OTLP SDK 自带配置可由环境变量控制）。

## 3. 可选方案

### 3.1 Prometheus 指标实现

| 方案 | 说明 | 取舍 |
|---|---|---|
| A. 引入 `prometheus-client`（选中） | 标准 Counter/Histogram/REGISTRY，`/metrics` 直接 generate_latest | 成熟、低开销；新增一个纯 Python 依赖，需同步 requirements.txt 哈希锁 |
| B. 自研 JSON 计数 + 文本输出 | 无新依赖 | 需自己实现标签、直方图分桶与线程安全，易出错 |

选择 A：`prometheus-client` 在 pyproject 与 `scripts/requirements.sh` 导出。指标对象在模块级注册，多 worker 下各自暴露（Prometheus scrape 多实例）。

### 3.2 Tracing 实现

| 方案 | 说明 | 取舍 |
|---|---|---|
| A. 标准 OpenTelemetry SDK，OTLP/HTTP 可选启用（选中） | 加 `opentelemetry-sdk` + `opentelemetry-exporter-otlp-proto-http`；`AGENT_OTEL_ENABLED=false` 时用 `TracerProvider` no-op；span 用 contextmanager 封装 | 生态兼容；依赖较多但仅 agent-runtime |
| B. 自研 JSON span 写日志 | 无新依赖 | 无法对接 Jaeger/Tempo/云 APM，价值有限 |

选择 A。`observability.py` 暴露：
- `init_tracing(settings) -> None`（lifespan 启动调用；幂等；失败只记日志不阻断启动）；
- `span(name, **attributes)` contextmanager：内部 `tracer.start_as_current_span`，异常时 `record_exception` + `set_status(ERROR)`，无论是否启用都可安全使用。

### 3.3 看板数据来源

| 方案 | 说明 | 取舍 |
|---|---|---|
| A. 用 PostgreSQL 现有表聚合（`agent_runs` / `agent_events` / `llm_usage`）（选中） | 看板 API 只读聚合，近 7/30 天数据量可控；为 `agent_runs.started_at`、`llm_usage.created_at` 已有索引 | 与 Prometheus 互补：Prometheus 看实时速率/告警，看板看成本与历史；无需引入 TSDB |
| B. 只能查 Prometheus | 需要部署 Prometheus 并配置查询 API | 违反「不强制外部设施」 |

选择 A。新增必要索引如有（`agent_runs.started_at` 已有查询模式；按需在迁移中加）。

## 4. 详细设计

### 4.1 配置（`framework/config.py`）

| 环境变量 | 默认 | 含义 |
|---|---|---|
| `AGENT_OTEL_ENABLED` | false | 启用 OTel tracing |
| `AGENT_OTEL_SERVICE_NAME` | `agent-runtime` | service.name |
| `AGENT_OTEL_EXPORTER_OTLP_ENDPOINT` | 空 | OTLP/HTTP collector 地址（如 `http://otel-collector:4318`）；启用但为空时用默认 localhost |
| `AGENT_METRICS_ENABLED` | true | 是否暴露 `/metrics` 与记录指标 |

### 4.2 Span 埋点位置

- `framework/agent.py` `run`/`resume` 外层：`agent.run` span（属性 `agent.name`、`run_id`、`session_id`、`model`、`user_id`），并在 `finish` 时设置 `stop_reason`、`llm_calls`、`tokens`；
- `framework/agent.py` `model_node`：围绕模型调用 `llm.call` span（`provider`、`model`、`attempts`、`fallback_index`、`stream` 属性，结束时 `prompt_tokens`、`completion_tokens`、`duration_ms`）；
- `framework/agent.py` `execute_tools`：`tool.execute` span（`tool`、`approval_required`/`blocked`、`ok`、`duration_ms`）；
- `app.py` 审批等待可记录 `approval.wait` span（或在 `approval` 事件处记录耗时属性）；
- sandbox 调用：`workspaces` / sandbox 客户端外层 `sandbox.request` span（方法、路径、状态码）；通过 `traceparent` 头向下游传递 W3C trace context（若 SDK 提供 `TraceContextTextMapPropagator`，注入 httpx 请求头）。
- 禁止把消息正文、arguments、API Key、用户 token 写入 span 属性。

### 4.3 指标埋点位置

- `observability.py` 定义并注册所有 Counter/Histogram，提供薄封装函数 `record_run(...)`、`record_llm_call(...)`、`record_tool_call(...)`、`record_approval(...)`、`record_tokens(...)`；
- `framework/agent.py` 在运行结束（`finish_node`/`_to_agent_result` 路径，包括异常/取消）调用 `record_run`；`model_node` 调用 `record_llm_call` 与 `record_tokens`（`attempts`/`fallback_index` 来自 `response_metadata["gateway_attempts"]`/`["gateway_fallback_index"]`，由 `llm_adapter.py` 从 `LLMResponse` 写入）；
- `execute_tools` 在工具结果确定后调用 `record_tool_call`；
- `app.py` 审批 resolve 时调用 `record_approval(decision)`；
- `GET /metrics` 返回 `generate_latest(REGISTRY)`，`Content-Type: text/plain; version=0.0.4`；`AGENT_METRICS_ENABLED=false` 时返回 404/空。无鉴权（内部端口；文档说明不要经 gateway 暴露）。
- 测试通过读取 `REGISTRY` 或直接 scrape `/metrics` 文本断言指标名与标签，避免测试间污染（用独立 registry 或在用例前后清理）。

### 4.4 ResilientGateway 指标透传

- `ai_message_from_response`：`response_metadata["gateway_attempts"] = response.attempts`、`response_metadata["gateway_fallback_index"] = response.fallback_index`；
- `_accumulate_message`：累加 `metrics["llm_retries"] += max(0, attempts - 1)`、`metrics["llm_fallbacks"] += (fallback_index)`（按实际响应模型归因到 `model_usage[model]` 的 `retries`/`fallbacks`）；
- `Usage` pydantic 模型增加 `llm_retries: int = 0`、`llm_fallbacks: int = 0`（默认值保证旧数据兼容），`_usage_from_state` 透传；
- 看板 overview 从 `agent_runs.metrics` JSONB 聚合 retries/fallbacks（缺失按 0）。

### 4.5 管理 API 设计

统一时间参数：`from`/`to` ISO 8601（缺省近 30 天，UTC），非法返回 400；`group_by` 校验白名单。

`GET /api/admin/observability/overview` 响应：

```json
{
  "from": "...", "to": "...",
  "runs": {"total": 100, "completed": 90, "error": 2, "cancelled": 3, "loop_cap": 1, "quota_exceeded": 4},
  "error_rate": 0.02,
  "latency_ms": {"avg": 1234.5, "p95": 3456.0},
  "tokens": {"prompt": 120000, "completion": 30000, "cached": 10000},
  "cost_usd": 1.2345,
  "tools": [{"tool": "search", "calls": 10, "failures": 1, "failure_rate": 0.1, "avg_duration_ms": 120.0}],
  "approvals": {"approved": 5, "rejected": 1, "cancelled": 0},
  "llm_retries": 3,
  "llm_fallbacks": 1
}
```

- 运行指标来自 `agent_runs`（`started_at` 在区间内）：状态计数、`metrics->>'latency_ms'`、token、`llm_calls`、`llm_retries`、`llm_fallbacks`；
- 费用与 token 总量优先用 `llm_usage` 区间聚合（更准确，含逐模型）；
- 工具指标从 `agent_events` 中 `kind='tool_result'` 且 `created_at` 在区间内的 payload 聚合（`payload->>'tool_name'`、`payload->>'ok'`；耗时若 event payload 有 `duration_ms` 则使用，否则不计平均耗时并返回 null）；
- 审批从 `agent_events` 的 `approval_resolved` 扩展事件或审批表审核状态聚合（按实现时可用字段，缺失则返回 0）。

`GET /api/admin/usage/timeseries`：按 UTC 日期 `date_trunc('day', created_at)` 与 `group_by` 聚合 `llm_usage`：

```json
{"group_by":"model","interval":"day","from":"...","to":"...",
 "rows":[{"date":"2026-12-21","group":"deepseek-chat","prompt_tokens":100,"completion_tokens":50,"cost_usd":0.01,"calls":2}]}
```

（`calls` 为 `llm_usage` 行数或按需扩展；变更 A 每 run 每模型一行，可作为调用次数的近似，文档写明。）

### 4.6 Web Console 看板

- 路由 `/observability`（`meta: { admin: true }`，导航栏仅管理员可见，沿用现有管理入口方式）；
- 时间范围切换：近 7 天 / 近 30 天；
- 指标卡：总运行、错误率、平均延迟、总 token、总费用、重试/fallback、工具失败率；
- 趋势图：按天 token 与费用（SVG 折线/柱状，纯 CSS/SVG 实现；遵循 dataviz 设计规范，不新增图表库依赖）；
- 明细表：按模型成本（来自 `/api/admin/usage/summary` 或 timeseries）、工具失败率表、状态分布；
- 空数据/加载失败状态处理；
- 组件单测（vitest）覆盖 API 调用与渲染关键数字。

## 5. 测试

- `tests/test_observability.py`：
  - `/metrics` 暴露预期指标名；执行一次 FakeGateway 运行后 `agent_runs_total{stop_reason="completed"}`、`llm_calls_total`、`tokens_total` 增加；
  - `ResilientGateway` 重试与 fallback 的 attempts/fallback_index 写入响应元数据与 `metrics.llm_retries`/`llm_fallbacks`；
  - OTel 启用时用内存 exporter 断言 `agent.run` / `llm.call` / `tool.execute` span 存在且属性不含敏感字段；关闭时无异常；
  - overview / timeseries API 权限（非管理员 403）、参数校验、聚合正确性；
  - 工具失败率聚合（构造 tool_result 成功/失败事件）。
- 前端：`npm run build` + vitest 组件测试。
- 全量 `uv run pytest` 回归。

## 6. 默认值与取舍

- OTLP 默认关闭；不引入外部基础设施；
- 看板数据源 PostgreSQL，Prometheus 端点用于实时告警；
- 不采集 prompt/正文/参数到 span，仅结构化元数据；
- 不新增图表库（SVG 自绘），不增加前端包体；
- 依赖新增仅 agent-runtime：`prometheus-client`、`opentelemetry-api`、`opentelemetry-sdk`、`opentelemetry-exporter-otlp-proto-http`；需更新 `agent-runtime/requirements.txt`（`scripts/requirements.sh` 导出）。
