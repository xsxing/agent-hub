# Proposal

## Why

多轮对话每一轮都会把 system prompt、工具定义与历史消息整段重新发送给模型；供应商侧的前缀缓存（prompt/context caching）可以显著降低输入 token 成本与首 token 延迟，但命中率取决于应用是否让缓存前缀保持稳定。当前网关只采集 `prompt_tokens` / `completion_tokens`，不记录供应商上报的缓存命中 token；项目也没有把“稳定前缀、易变内容后置”的契约固定下来，缺少缓存重置原因的诊断，且没有显式表达供应商之间的缓存能力差异（OpenAI/DeepSeek 自动、Anthropic 显式、GLM/自定义需核实）。

## What Changes

- 明确缓存稳定前缀契约：按供应商渲染顺序，工具定义与静态 system prompt 位于 messages 之前，并在同一会话内保持字节稳定；时间戳、运行/会话标识、随机排序等易变内容不得进入稳定前缀。
- memory 与结构化摘要保持逻辑分层（位于静态前缀之后、历史之前），不强制拆成独立 system 消息；序列化时允许按供应商兼容性合并，合并必须保持层序和确定性内容。
- 工具定义继续按名称确定排序；工具集合变化视为一次缓存重置。
- 会话内历史追加式增长；压缩是唯一允许的历史重写，并视为显式缓存重置。
- 显式声明供应商缓存能力：自动前缀缓存、需显式创建、未提供；本次只实现自动路径，不向未确认的供应商发送缓存参数，显式缓存保留能力位。
- 网关归一化供应商上报的缓存用量：兼容 DeepSeek `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens`、OpenAI 兼容 `prompt_tokens_details.cached_tokens` / `cached_tokens`、litellm/Anthropic `cache_read_input_tokens` / `cache_creation_input_tokens`；缺失字段不补零、不推断。
- 运行指标与 `GET /api/agents/<name>/chat/<sid>/usage` 增加缓存 token 汇总、命中率与成本口径；运行指标记录可识别的缓存重置原因（压缩、memory 变化、工具集合变化、模型/供应商切换）。
- 不做应用层响应缓存/语义缓存，不接入显式 `cache_control`、供应商缓存创建、TTL 管理或预热。

## Capabilities

### New Capabilities

- `prompt-cache`: 模型侧前缀缓存的标准契约：稳定前缀、供应商缓存能力分类、缓存用量归一化、命中率与失效诊断。

### Modified Capabilities

- `agent-llm-gateway`: 用量指标与流式用量聚合纳入供应商上报的缓存 token，并明确缓存成本口径。

## Impact

- 后端 `agent-runtime`：`framework/llm.py`（同步/流式 usage 解析、缓存成本）、`framework/llm_adapter.py`（指标元数据透传）、`framework/agent.py`（指标聚合）、`framework/models.py`（`Usage` 字段）、`framework/persistence.py`（`RunStore.usage` 聚合与命中率）、`app.py`（上下文组装、usage 接口、重置原因）、`context/service.py`（层序与压缩重置）、`framework/tools.py`（确定性序列化契约）、`memory/service.py`（memory 文本确定性）。
- API：`GET /api/agents/<name>/chat/<sid>/usage` 新增缓存字段、命中率、`cost_basis` 与重置原因汇总；仅新增字段，保持向后兼容。
- 数据：无 schema 迁移，`agent_runs.metrics` 为 JSONB，新增键即可。
- 文档与测试：`docs/api-reference.md`、`docs/agent-framework.md`、`docs/operations.md`；新增网关多供应商 usage 解析、流式缓存用量、指标聚合、稳定前缀、memory/摘要层序、压缩重置与命中率计算测试。
