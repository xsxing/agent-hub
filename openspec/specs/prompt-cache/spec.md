# prompt-cache Specification

## Purpose

定义模型侧前缀缓存（prompt/context caching）的标准行为：通过稳定的工具与 system 前缀、追加式历史和供应商能力分类提高缓存命中率，并归一化、持久化与诊断缓存用量。

## Requirements

### Requirement: 缓存稳定前缀

系统 MUST 让工具定义与静态 system prompt 组成缓存稳定前缀：按供应商渲染顺序，二者位于 messages 之前，并在同一会话内保持字节级稳定。逻辑层序 MUST 为：静态 system prompt、工具定义、memory、结构化摘要、历史消息、本次消息。时间戳、运行/会话标识、随机排序等易变内容 MUST NOT 进入稳定前缀。

#### Scenario: 静态前缀稳定

- **WHEN** 同一会话连续两轮对话且 memory、摘要与工具集合均未变化
- **THEN** 两轮发送的静态 system prompt 与工具定义在顺序、字段与内容上完全一致

#### Scenario: 易变内容不进入前缀

- **WHEN** 一次运行带有当前时间、运行标识或会话标识等易变信息
- **THEN** 这些内容不位于稳定前缀中，或只出现在稳定前缀之后的层

#### Scenario: 工具定义序列化确定

- **WHEN** 同一工具集合被两次组装为模型请求
- **THEN** 工具定义数组的顺序与内容完全一致

#### Scenario: 工具集合变化构成重置

- **WHEN** 同一会话新增或移除工具
- **THEN** 系统把稳定前缀的变化视为一次缓存重置，并记录对应原因

### Requirement: 可变层可替换

memory 与结构化摘要 MUST 作为稳定前缀之后的逻辑层，位于历史消息之前；memory 更新 MUST NOT 改变静态 system prompt 或工具定义。实现 MAY 将其内联在 system 消息中或拆为独立 system 消息；合并为单条 system 消息时 MUST 保持逻辑层序与确定性内容。

#### Scenario: memory 更新只影响其后

- **WHEN** 同一会话的 memory 内容从版本 A 更新为版本 B
- **THEN** 静态 system prompt 与工具定义保持不变，只有 memory 层及其后的内容可能变化

#### Scenario: 摘要位于 memory 之后

- **WHEN** 会话存在 active 结构化摘要与 memory
- **THEN** 模型输入中的摘要位于 memory 层之后、历史消息之前

#### Scenario: 单条 system 消息兼容

- **WHEN** 供应商只接受一条 system 消息
- **THEN** 系统按逻辑层序将静态 system prompt、memory 与摘要合并为一条 system 消息，顺序与内容保持确定

#### Scenario: memory 内容确定性

- **WHEN** 同一组 memory 记录被多次组装
- **THEN** 生成的 memory 文本与条目顺序完全一致，不包含时间戳或随机值

### Requirement: 追加式历史

同一会话内，历史消息 MUST 追加式增长；除上下文压缩触发的一次显式缓存重置外，系统 MUST NOT 重写、移动或删除既有历史消息。压缩后 MUST 以新的稳定前缀继续对话，并把压缩视为缓存失效点而不是错误。

#### Scenario: 多轮对话保持前缀

- **WHEN** 会话从第 N 轮继续到第 N+1 轮且未触发压缩
- **THEN** 第 N 轮的完整模型输入是第 N+1 轮输入的前缀

#### Scenario: 压缩构成显式重置

- **WHEN** 上下文压缩替换了较早消息并注入摘要
- **THEN** 后续请求从新的稳定前缀开始，系统按缓存失效处理且不报错

#### Scenario: 压缩后重新建立稳定前缀

- **WHEN** 压缩完成后连续进行多轮对话且未再次压缩
- **THEN** 压缩后的稳定前缀在这些轮次中保持一致

### Requirement: 供应商缓存能力分类

系统 MUST 按供应商/模型声明缓存能力：自动前缀缓存、需显式创建或未提供；MUST NOT 假设所有供应商都自动缓存。对未确认能力的供应商 MUST NOT 发送未经验证的缓存参数；MUST 只记录其实际上报的缓存字段。

#### Scenario: 自动前缀缓存

- **WHEN** 供应商被标记为自动前缀缓存（如 DeepSeek 或已确认的 OpenAI 兼容模型）
- **THEN** 系统不发送显式缓存参数，依靠稳定前缀获得命中，并按 usage 记录缓存字段

#### Scenario: 需显式创建

- **WHEN** 供应商的缓存能力标记为需显式创建且本次变更未启用该路径
- **THEN** 系统不发送缓存参数，按无缓存运行，不伪造命中指标

#### Scenario: 未提供缓存

- **WHEN** 供应商没有缓存能力或响应不含缓存字段
- **THEN** 系统正常记录普通 usage，不输出缓存键

#### Scenario: 自定义供应商待核实

- **WHEN** 供应商为 custom 且未确认缓存能力
- **THEN** 能力标记为 unknown，系统只记录其上报的缓存字段，不发送缓存参数

### Requirement: 缓存用量归一化

网关 MUST 把供应商返回的缓存用量归一化为 `cache_hit_tokens`、`cache_miss_tokens`、`cache_write_tokens`，至少兼容 DeepSeek 的 `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens` 与 OpenAI 兼容的 `prompt_tokens_details.cached_tokens` / `cached_tokens`。供应商未提供的字段 MUST 省略，MUST NOT 用推算值冒充供应商返回值。

#### Scenario: DeepSeek 缓存用量

- **WHEN** 响应 usage 包含 `prompt_cache_hit_tokens=100` 与 `prompt_cache_miss_tokens=900`
- **THEN** 归一化结果为 `cache_hit_tokens=100`、`cache_miss_tokens=900`

#### Scenario: OpenAI 兼容缓存用量

- **WHEN** 响应 usage 包含 `prompt_tokens_details.cached_tokens=300` 且没有未命中字段
- **THEN** 归一化结果为 `cache_hit_tokens=300`，`cache_miss_tokens` 省略

#### Scenario: 供应商未提供缓存用量

- **WHEN** 响应 usage 不含任何缓存字段
- **THEN** 指标中不出现缓存键，运行仍正常结束

#### Scenario: 流式缓存用量

- **WHEN** 流式响应的 usage 分片包含缓存字段
- **THEN** 流结束后的聚合用量与同步调用包含相同的缓存字段

### Requirement: 缓存失效可诊断

系统 MUST 在运行指标中记录可识别的缓存重置原因：上下文压缩、memory 内容变化、工具集合变化、模型或供应商切换；无法识别时 MUST 留空，MUST NOT 猜测。缓存重置原因 MUST 可按会话查询，用于解释命中率下降。

#### Scenario: 压缩记录

- **WHEN** 一次运行触发了上下文压缩
- **THEN** 运行指标记录压缩导致的缓存重置原因

#### Scenario: memory 变化记录

- **WHEN** 本次运行的 memory 内容与上次运行不同
- **THEN** 运行指标记录 memory 变化导致的缓存重置原因

#### Scenario: 工具或模型变化记录

- **WHEN** 本次运行的工具集合、模型或供应商与上次运行不同
- **THEN** 运行指标记录对应的缓存重置原因

#### Scenario: 无重置留空

- **WHEN** 本次运行未识别到任何缓存重置
- **THEN** 运行指标不记录重置原因，而不是填充默认值

#### Scenario: 零命中可诊断

- **WHEN** 连续两个运行使用相同稳定前缀且 `cache_hit_tokens` 为 0
- **THEN** 用量查询返回的缓存字段与重置原因可用于判断是供应商能力、前缀变化还是供应商未命中

### Requirement: 缓存命中率与成本

会话用量查询 MUST 返回缓存命中、未命中与写入 token 的汇总，以及缓存命中率。命中率 MUST 按 `hit / (hit + miss)` 计算；缺少未命中 token 时按 `hit / prompt_tokens` 计算；两者都不可用时 MUST 不返回命中率。成本 SHOULD 在可获取缓存价格时按缓存价计算，否则 MUST 把成本标注为未计缓存优惠的上限估算。

#### Scenario: 计算命中率

- **WHEN** 会话汇总得到 `cache_hit_tokens=400`、`cache_miss_tokens=600`
- **THEN** 用量查询返回两项汇总值以及 `0.4` 的缓存命中率

#### Scenario: 多运行聚合

- **WHEN** 同一会话的多次运行分别记录缓存命中与未命中 token
- **THEN** 用量查询先累加 token，再按汇总值计算命中率，而不是平均各次运行的比例

#### Scenario: 缺少未命中 token

- **WHEN** 汇总只有 `cache_hit_tokens` 与 `prompt_tokens`
- **THEN** 命中率按 `cache_hit_tokens / prompt_tokens` 计算

#### Scenario: 无法计算命中率

- **WHEN** 会话没有任何缓存 token 或 prompt token
- **THEN** 用量查询不返回命中率字段，其余用量字段正常返回

#### Scenario: 缓存成本口径

- **WHEN** 供应商或定价信息包含缓存命中价格
- **THEN** 成本按缓存命中价格计算；无法获取缓存价格时，响应把成本标注为未计缓存优惠的上限估算
