# Tasks

## 1. 网关缓存用量与供应商能力

- [x] 1.1 在模型网关中增加缓存用量提取函数，兼容 DeepSeek、OpenAI 兼容与 litellm/Anthropic 形状，缺失字段不补零；在 `tests/test_agent_framework_llm.py` 增加多形状单元测试并运行 `pytest tests/test_agent_framework_llm.py -k cache` 通过。
- [x] 1.2 把缓存字段接入同步 `chat` 与流式 `stream_chat` 的 usage 结果，复用同一提取函数；增加同步与流式各一例断言缓存字段一致的测试并通过。
- [x] 1.3 增加供应商缓存能力分类（`auto` / `explicit` / `none` / `unknown`），DeepSeek 与已确认的 OpenAI 兼容模型走 `auto`，GLM / custom 默认 `unknown`；测试断言不向未确认供应商发送缓存参数并通过。
- [x] 1.4 实现成本口径：可解析缓存价格时按缓存价计算并标记 `cache_aware`，否则按非缓存价格估算并标记 `upper_bound`；增加两种口径与“成本不可得”测试并通过。

## 2. 指标持久化与会话查询

- [x] 2.1 扩展 `Usage` 模型与运行指标累加，加入 `cache_hit_tokens` / `cache_miss_tokens` / `cache_write_tokens`；增加测试断言运行结束后的 `agent_runs.metrics` 含缓存键，缺字段的运行不含缓存键并通过。
- [x] 2.2 扩展 `RunStore.usage`：先累加 token 再计算命中率，支持 `hit/(hit+miss)`、`hit/prompt_tokens` 与不可计算三种情况；增加多运行聚合测试，验证命中率不是比例平均值并通过。
- [x] 2.3 扩展 `GET /api/agents/<name>/chat/<sid>/usage` 响应，新增缓存 token 汇总、`cache_hit_rate`、`cost_basis` 与重置原因汇总，既有字段保持不变；在 `tests/test_agent_framework_api.py` 增加接口测试并通过。
- [x] 2.4 更新 `docs/api-reference.md` 与 `docs/agent-framework.md` 的 usage 字段、命中率与成本口径说明；按文档中的响应示例核对字段名与实际接口一致。

## 3. 稳定前缀与逻辑层

- [x] 3.1 审计并确保静态 system prompt 不包含时间戳、运行/会话标识或随机值；增加“相同静态输入两次组装得到一致前缀”的测试并通过。
- [x] 3.2 固化逻辑层序“静态 system → memory → 摘要 → 历史 → 本次消息”，保持 memory 内联或按需拆分均可；增加带 memory 与摘要的顺序测试，并断言 memory 文本与条目顺序确定并通过。
- [x] 3.3 保持工具定义按名称排序的确定性，增加回归测试断言两次组装的工具数组完全一致、工具集合变化被识别为缓存重置并通过。
- [x] 3.4 更新 `docs/agent-framework.md` 的上下文层序与稳定前缀说明；按文档描述核对实际消息顺序一致。

## 4. 追加式历史、压缩重置与诊断

- [x] 4.1 验证并固化会话内历史追加式增长：存在 checkpoint 时每轮只追加、不从数据库重新种子；增加测试断言第 N 轮输入是第 N+1 轮输入的前缀并通过。
- [x] 4.2 把压缩作为显式缓存重置：压缩后重建摘要层并继续对话，记录 `compression` 重置原因；增加“压缩后连续两轮前缀稳定”与重置原因测试并通过。
- [x] 4.3 实现运行级 `prefix_signature`（工具 + 静态 system + 模型/供应商，运行开始计算一次），记录 `memory_changed` / `prefix_changed` / `model_changed` / `provider_changed` 等重置原因；增加跨运行比较测试并通过。
- [x] 4.4 在 `docs/operations.md` 补充缓存观测与诊断说明（命中率下降时检查重置原因、供应商能力与静默失效源）；按文档步骤核对指标可查询。

## 5. 集成验证

- [x] 5.1 增加端到端测试：FakeGateway 返回带缓存字段的 usage，完成一次 chat 后调用 usage 接口，断言命中 token、命中率、成本口径与重置原因符合预期并通过。
- [x] 5.2 运行 `pytest tests/test_agent_framework_llm.py tests/test_agent_framework_api.py tests/test_agent_memory.py tests/test_context_compression.py` 全绿，并运行项目既有 lint/类型检查（`ruff check`、`mypy` 或 `pyproject.toml` 配置的命令）通过。
- [x] 5.3 回归验证同步 chat、流式 chat、审批与压缩流程无行为变化，确认现有测试套件通过。

## Workflow follow-up

- 按项目评审要求完成评审后归档本变更。
- 归档后核对主规格是否已生成 `prompt-cache` 能力并更新 `agent-llm-gateway`。
