# Design

## Context

- 模型请求由 `agent-runtime` 的 LangGraph 运行时组装：`build_agent_messages` 生成 `system + 最近历史 + 本次消息`；存在 checkpoint 时只追加 `SystemMessage`（稳定 id `system:<thread_id>`）与 `HumanMessage` 作为增量输入。
- `prepare_context` 钩子当前把 memory 文本拼接到第一条非摘要 system 消息的末尾，再交给 `compress_context`。因为 memory 位于静态提示词之后，静态前缀本身仍可命中；但项目没有把“稳定前缀”作为契约固定下来，也缺少稳定性回归测试。
- 压缩模块已支持多条连续 system 消息：`_split_static_prefix` 保护开头 system 层，`_ensure_summary_message` 把摘要插到 system 层之后，天然形成“memory → 摘要 → 历史”的顺序。
- 工具定义由 `ResolvedTools` 按名称排序后转换为 OpenAI function 定义，序列化顺序已经确定；`to_openai_messages` 只输出 role/content/tool_calls 等协议字段，不泄漏 LangChain 消息 id。
- 网关 `LitellmGateway` / `OpenAICompatibleGateway` 目前只解析 `prompt_tokens` / `completion_tokens` / `total_tokens`；指标经 `response_metadata.gateway_usage` 聚合进 `agent_runs.metrics`（JSONB），由 `RunStore.usage` 汇总，经 `GET /api/agents/<name>/chat/<sid>/usage` 暴露。
- 供应商包括 DeepSeek（自动上下文缓存）与 GLM / 自定义 OpenAI 兼容地址（缓存能力需按模型核实）；本次不引入 Anthropic 兼容供应商。
- 约束：不改数据库 schema；不引入新依赖；所有产物使用 zh-CN。

## Goals / Non-Goals

**Goals:**

- 把“工具定义 + 静态 system prompt”固定为缓存稳定前缀，并让易变内容后置。
- 保持 memory / 摘要为可替换的逻辑层，不强制改变现有消息结构。
- 显式表达供应商缓存能力差异，只对已确认的自动缓存供应商依赖前缀命中。
- 归一化、持久化并查询缓存命中/未命中/写入 token、命中率与成本口径。
- 记录可识别的缓存重置原因，便于解释命中率下降。
- 保持同步/流式、审批、压缩、回放与 API 语义不变。

**Non-Goals:**

- 不实现显式 `cache_control`、供应商缓存创建/预热 API 或 TTL 管理；只保留能力位。
- 不做应用层响应缓存、语义缓存或跨会话共享缓存。
- 不新增前端用量面板；本次只到持久化与 API 字段。
- 不调整上下文窗口预算、压缩触发阈值或滞回策略。
- 不改变认证/会话令牌的缓存方式。
- 不做逐请求的 prefix diff；诊断只在运行级别计算。

## Decisions

### D1: 固定缓存稳定前缀契约

- 前缀缓存是 **token 级**的：稳定前缀由工具定义与静态 system prompt 组成。按供应商渲染顺序，二者位于 messages 之前（Anthropic 文档明确 `tools → system → messages`；OpenAI 兼容供应商以实际序列化为准）。
- 静态 system prompt 不得包含时间戳、运行 id、会话 id、随机值或每次请求生成的内容；这些内容只能进入可变层或请求末尾。
- 工具定义继续按名称排序；同名工具按来源顺序去重。工具集合变化会使稳定前缀变化，视为一次缓存重置。
- 新增契约测试：相同静态输入两次组装必须得到字节一致的工具数组与静态 system prompt。

**替代方案**：依赖供应商自动缓存、不做任何契约约束。否决原因：静默失效源（时间戳、随机排序、工具集合变化）会让命中率长期为 0，且请求仍然成功，难以发现。

### D2: 逻辑分层，不强制拆分 system 消息

- 逻辑层序固定为：静态 system prompt → memory → 结构化摘要 → 历史 → 本次消息。工具定义作为请求参数位于 messages 之前。
- 因为前缀缓存按 token 匹配，memory 内联在静态 system prompt 末尾同样能保留静态前缀命中；把 memory 拆成独立 system 消息不是缓存收益，只是实现选择。本次保留现有内联方式，或按需拆分，二者都必须满足 D1 的稳定性契约。
- 如果供应商只接受一条 system 消息，序列化时按逻辑层序合并；合并必须保持确定性与层序。
- memory 文本必须确定性生成：条目按稳定顺序输出，不包含时间戳或随机值。摘要继续位于 memory 之后、历史之前。

**替代方案**：强制 memory 独立成 system 消息。否决原因：对缓存没有额外收益，且部分 OpenAI 兼容实现只接受单条 system 消息，增加兼容成本。

### D3: 追加式历史与压缩重置

- 存在 checkpoint 时，每轮只追加新消息，不改写既有历史；`history_limit` 仅在新建 thread、从数据库恢复种子历史时生效，不构成逐轮滑动。
- 压缩是唯一允许重写历史的路径：删除被摘要覆盖的消息并插入摘要消息。压缩后从新前缀重新建立缓存，视为显式重置；现有压缩阈值与滞回保持不变。

### D4: 供应商缓存能力分类

- 网关按供应商/模型维护缓存能力：`auto`（自动前缀缓存，如 DeepSeek 与已确认的 OpenAI 兼容模型）、`explicit`（需显式创建缓存，如 Anthropic `cache_control` 或部分 GLM 版本）、`none` / `unknown`。
- 本次只实现 `auto` 路径：不发送任何缓存参数，依靠稳定前缀命中，按 usage 记录缓存字段。
- `explicit` 与 `unknown` 不发送未经验证的缓存参数；`unknown` 默认用于 GLM / custom，直到按模型核实。
- 能力分类集中维护，不散落在业务代码；后续接入显式缓存时只扩展该类。

**替代方案**：假设所有 OpenAI 兼容供应商都自动缓存。否决原因：供应商与模型能力不一致，发送未验证参数可能报错，或产生虚假的命中预期。

### D5: 缓存用量归一化

在网关内增加统一的缓存用量提取，兼容 dict 与对象两种 usage 形状：

| 供应商形状 | 字段 | 归一化 |
|---|---|---|
| DeepSeek | `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens` | `cache_hit_tokens` / `cache_miss_tokens` |
| OpenAI 兼容 | `prompt_tokens_details.cached_tokens` 或 `cached_tokens` | `cache_hit_tokens` |
| Anthropic 兼容 / litellm | `cache_read_input_tokens` / `cache_creation_input_tokens` | `cache_hit_tokens` / `cache_write_tokens` |

- 只输出供应商实际提供的字段；缺失字段不补零、不推断，避免把“未上报”误判为“未命中”。
- 流式路径复用同一提取函数；多个分片带 usage 时以最后一个有效 usage 为准。
- 不使用 litellm 的单一归一化结果作为唯一来源，因为自定义 OpenAI 兼容地址不保证被 litellm 识别。

### D6: 指标聚合、命中率与成本口径

- `Usage` 增加可选字段 `cache_hit_tokens`、`cache_miss_tokens`、`cache_write_tokens`；运行指标沿用现有 JSONB，不迁移。
- 每次模型调用把缓存字段累加进运行指标；`RunStore.usage` 先累加各运行的 token，再计算命中率，避免“比例的平均值”错误。
- 命中率规则：`hit / (hit + miss)`；缺少 miss 时用 `hit / prompt_tokens`；两者都无法计算时不返回该字段。
- 成本：优先使用供应商返回的成本或能解析出缓存价格的定价信息；无法获取缓存价格时，沿用非缓存价格估算，并在响应中把 `cost_basis` 标为 `upper_bound`；可获取时标为 `cache_aware`。`cost` 字段保持数值型，新增字段向后兼容。
- `/usage` 响应新增缓存 token 汇总、`cache_hit_rate`、`cost_basis` 与重置原因汇总；既有字段不变。

### D7: 缓存失效诊断

- 运行开始时计算一次 `prefix_signature`：对工具定义、静态 system prompt、模型与供应商的确定性序列化取 SHA-256；不逐 LLM 调用比较，不持久化提示词正文。
- 与前一次运行的签名、memory 文本摘要、模型/供应商比较，结合本次压缩统计，写入运行指标 `cache_reset_reasons`：`compression`、`memory_changed`、`prefix_changed`、`model_changed`、`provider_changed`。
- 无法识别原因时留空，不猜测；`/usage` 返回重置原因汇总，便于解释命中率下降。
- 连续相同签名但 `cache_hit_tokens` 为 0 时，诊断信息可用于判断是供应商能力、前缀变化还是供应商未命中；不额外引入逐请求 diff。

### D8: 兼容与回滚

- 旧运行记录的 `metrics` 没有缓存键，聚合时按缺失处理，不影响历史查询。
- 现有 checkpoint 不需要迁移；memory 继续按现有方式注入，只增加确定性契约与测试。
- 回滚只需回退应用版本；新增指标键被旧代码忽略，API 新增字段消失但既有字段不变。

## Risks / Trade-offs

- [供应商缓存是 best-effort，可能被驱逐、未达最小缓存单元或 TTL 到期] → 缓存指标只用于观测与成本估算，不驱动任何业务分支；命中率下降不影响请求正确性。
- [GLM / 自定义供应商缓存能力未知] → 默认 `unknown`，不发送缓存参数，只记录实际上报字段；核实后再升级为 `auto` 或 `explicit`。
- [memory 内联时仍会从 memory 处开始失效，memory 变化会重置其后的历史缓存] → 这是前缀缓存的固有边界；静态 system prompt 与工具定义仍然命中，可接受。
- [供应商可能不接受多条 system 消息] → 允许按逻辑层序合并为单条 system 消息；契约测试覆盖合并后的顺序与内容。
- [缓存写入成本高于读取，短前缀可能完全不缓存] → 在文档中说明缓存收益依赖复用与最小前缀；命中率与成本口径一起看。
- [成本估算与供应商账单可能不完全一致] → 通过 `cost_basis` 明确标注上限估算，避免把估算当账单。
- [压缩会重置缓存] → 视为预期行为并记录原因，不在压缩后立即再次压缩。

## Migration Plan

1. 先上线网关缓存用量解析、供应商能力分类与指标聚合（仅新增字段，无行为变化）。
2. 再上线稳定前缀契约测试、memory 确定性生成与缓存重置诊断；不改变现有消息结构。
3. 无需数据库迁移；`agent_runs.metrics` 沿用 JSONB。
4. 现有会话与 checkpoint 无需迁移；旧记录缺少缓存键时按缺失处理。
5. 回滚：回退应用版本即可；新增指标键与 API 字段可被旧版本安全忽略，历史数据保留。
