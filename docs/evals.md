# 评测回归（Eval Regression Harness）

`evals/` 提供离线、可重复执行的评测入口：读取 JSONL 用例，复用 `agent_runtime`
的 LLM 网关与 agent 系统提示词跑 agent / tool 用例，离线计算 RAG 指标，输出可比较
的 JSON 报告。它只读调用运行时能力，不写数据库、不触发工具审批，也不修改线上
服务行为；单元测试全部使用可注入的假网关/检索器，不需要网络或真实 API Key。

## 目录结构

```text
evals/
├── __init__.py
├── schema.py         用例/结果 dataclass 与 JSONL 校验
├── checks.py         确定性断言、RAG recall@k / MRR 指标函数
├── runner.py         EvalRunner、可注入 gateway/retriever、LLM-as-judge、报告比较
├── run.py            python -m evals.run 命令行入口
└── datasets/
    └── example.jsonl 示例数据集（agent / tool / rag 与反馈格式用例）
```

相关测试：`tests/test_evals.py`。

## 数据集格式（JSONL）

每行一个 JSON 对象；空行忽略；`id` 必须唯一。字段与变更 D（用户反馈导出）
对齐：`expected` 允许为 `null`，`metadata` 为自由对象。

```json
{
  "id": "string",
  "kind": "agent|tool|rag",
  "agent": "可选 agent 名",
  "input": {
    "messages": [{"role": "user", "content": "..."}],
    "query": "可选；rag 必填",
    "documents": [{"id": "doc-1", "content": "离线语料（可选）"}],
    "top_k": 5,
    "tools": []
  },
  "tools": [],
  "expected": {
    "contains": ["..."],
    "regex": "...",
    "equals": "...",
    "tool_name": "...",
    "arguments_include": {"k": "v"},
    "documents": ["doc-id-or-chunk-id"],
    "keywords": ["..."],
    "min_recall": 1.0,
    "min_mrr": 0.0
  },
  "metadata": {}
}
```

校验规则（非法行会报错并带行号）：

- `id`：非空字符串，数据集中唯一。
- `kind`：`agent`、`tool`、`rag` 之一。
- `agent`：可选非空字符串；缺省时 agent/tool 用例使用 `chat` 预设。
- `input`：
  - `messages`：OpenAI 风格消息数组，元素为 `{role, content}`；`role` 允许
    `system` / `user` / `assistant` / `tool`，`content` 必须是字符串。
  - `query`：字符串。`rag` 用例必填；`agent`/`tool` 用例未提供 `messages` 时，
    可用 `{"query": "..."}` 简写为一条 user 消息。
  - `documents`：可选离线 RAG 语料，元素需包含 `id`（或 `chunk_id` /
    `document_id`）与 `content`（也兼容 `text`）。
  - `top_k`：可选整数，默认 `5`，范围 `1..100`。
  - `tools`：可选，等价于顶层 `tools`；两者不能同时出现。
- `tools`（顶层）：OpenAI function calling 工具定义数组。`kind=tool` 时必须非空。
  `agent` 用例即使提供 `tools` 也不会传给网关（只有 tool 用例传工具）。
- `expected`：对象或 `null`；未知字段、非法正则、非法类型都会在加载时拒绝。
- `metadata`：任意 JSON 对象，默认为 `{}`；会原样带入 judge 上下文并保留在用例对象上。

### 确定性检查字段语义

| 字段 | 适用 | 语义 |
| --- | --- | --- |
| `contains` | agent/tool/rag | 所有字符串都出现在输出中才通过 |
| `regex` | agent/tool/rag | 使用 `re.search(pattern, output)` |
| `equals` | agent/tool/rag | 输出与期望字符串完全相等 |
| `keywords` | agent/tool/rag | 所有关键词都出现在输出中（独立检查名 `keywords`） |
| `tool_name` | agent/tool | 精确匹配 `tool_calls[0].name` |
| `arguments_include` | agent/tool | 期望对象是 `tool_calls[0].arguments` 的递归子集：映射逐层比较键，非映射值要求相等 |
| `documents` | rag | 相关文档/片段 id 列表；用于计算 RAG 指标（见下） |
| `min_recall` | rag | `recall@k` 通过阈值，默认 `1.0` |
| `min_mrr` | rag | `MRR` 通过阈值，默认 `0.0` |

说明：

- 所有字段都可选；`expected` 为 `null` 或没有任何确定性检查字段时，agent/tool 用例
  在未启用 `--judge` 时标记为 `skipped`（不是失败）。
- `arguments_include: {}` 表示只要求模型返回了 tool_call（不约束参数内容）。
- 对 RAG 用例，`contains` / `regex` / `equals` / `keywords` 会作用在检索结果正文
  拼接文本上；不参与文档匹配。

## 命令行用法

```bash
# 示例数据集（--dry-run 不调用模型，仅离线运行 RAG 演示；agent/tool 标记 skipped）
uv run python -m evals.run --dataset evals/datasets/example.jsonl --out report.json --dry-run

# 正常执行（agent/tool 用例使用 agent_runtime 的 LitellmGateway；需要 API Key）
uv run python -m evals.run --dataset evals/datasets/example.jsonl --out report.json

# 与基线比较；默认严格模式，新增失败或通过率下降返回退出码 1
uv run python -m evals.run --dataset evals/datasets/example.jsonl \
  --out report.json --compare baseline.json

# 子集与 judge
uv run python -m evals.run --dataset ds.jsonl --out report.json \
  --filter "agent-*,rag-*" --limit 10 --judge --judge-threshold 0.6
```

参数：

| 参数 | 说明 |
| --- | --- |
| `--dataset` | 必填，JSONL 用例路径 |
| `--out` | 报告输出路径；省略则把报告 JSON 打印到 stdout |
| `--compare` | 基线报告路径；运行时在报告中附加 `compare` 并打印差异摘要 |
| `--limit N` | 仅运行过滤后的前 N 条（N 为正整数） |
| `--filter` | 子集过滤：逗号分隔。纯 `agent`/`tool`/`rag` 按 kind 匹配；`kind:rag`、`id:prefix-*` 显式匹配；其余按 `id` 的 glob 匹配 |
| `--judge` | 启用 LLM-as-judge，对 agent 用例追加评分检查 |
| `--judge-threshold` | judge 通过阈值，默认 `0.5` |
| `--agent` | 覆盖所有 agent/tool 用例的 agent 名（默认取用例 `agent`，否则 `chat`） |
| `--dry-run` | 不调用模型：agent/tool 用例标记 skipped；RAG 仍离线执行 |
| `--allow-regression` | 只报告不阻断：即使存在新增失败/通过率下降/失败用例也返回 0 |

### 依赖注入与环境配置

CLI 正常路径复用 `agent_runtime.framework.llm.LitellmGateway` 与
`LLMConfig`，不读写数据库，也不读取 Hub Server 管理页的模型配置。环境变量：

| 环境变量 | 默认 | 说明 |
| --- | --- | --- |
| `EVAL_API_KEY` | 空 | 优先使用的模型 Key；为空回退 `DEEPSEEK_API_KEY` |
| `DEEPSEEK_API_KEY` | 空 | 既有 DeepSeek/模型 Key |
| `EVAL_PROVIDER` | `deepseek` | 传给 `LitellmGateway` 的 provider |
| `EVAL_BASE_URL` | `https://api.deepseek.com` | 模型服务基地址 |
| `EVAL_MODEL` | `deepseek-chat` | 模型名；为空依次回退 `DEEPSEEK_MODEL`、`deepseek-chat` |

- `--help`、纯 RAG 数据集以及 `--dry-run` 不需要任何 Key，也不会访问网络。
- 需要调用模型（选中了 agent/tool 用例且非 dry-run，或 agent 用例启用 judge）但未配置
  Key 时，CLI 会在调用前报错并返回退出码 2。
- 单元测试或自定义脚本可直接向 `EvalRunner` / `run_cases` 注入 `gateway`、
  `config`、`retriever`、`judge_gateway`、`judge_config`，例如使用
  `tests.fakes.FakeGateway` 与内存检索器；`evals.run.main(...)` 同样接受这些关键字
  参数以便测试 CLI 行为。

### 退出码（默认严格）

| 场景 | 退出码 |
| --- | --- |
| 成功；存在 `--compare` 时无新增失败且通过率未下降 | `0` |
| 未提供 `--compare` 但存在失败用例 | `1` |
| 提供 `--compare` 且存在新增失败或通过率下降 | `1` |
| 提供 `--allow-regression`（只观察） | `0`（除参数/数据/IO 错误外） |
| 参数、数据集校验、基线读取或 IO 错误 | `2` |

`--compare` 的判定只看**新增失败**（当前 `failed` 且基线不是 `failed`，基线中不存在的
新用例失败也算新增失败）和**通过率下降**；`avg_score` 变化会在差异中展示并写入报告，
但不单独触发失败。

## 指标定义

### 确定性检查与报告

- 结果 `status`：`passed` / `failed` / `skipped`。
- agent/tool 用例：存在确定性检查或 judge 检查时，全部通过才是 `passed`，否则 `failed`；
  没有任何检查时为 `skipped`。模型调用异常、未知 agent、judge 响应非法等会标记
  `failed` 并填写 `error`，不会静默通过。
- RAG 用例：`expected.documents` 为空时 `skipped`（`error` 说明原因）；否则执行检索
  并检查 `recall@k` 与 `mrr`。RAG 的 `score` 为 `recall@k`。
- 报告结构：

```json
{
  "summary": {
    "total": 6,
    "passed": 4,
    "failed": 1,
    "skipped": 1,
    "pass_rate": 0.8,
    "avg_score": 0.9,
    "latency_ms": 1234.5
  },
  "results": [
    {
      "id": "case-1",
      "kind": "agent",
      "status": "passed",
      "score": 0.9,
      "checks": [{"name": "contains", "passed": true, "detail": "全部包含"}],
      "output": "模型回答文本"
    }
  ],
  "compare": {}
}
```

- `results` 按 `id` 稳定排序，便于 diff 与比较。
- `pass_rate = passed / (passed + failed)`；`skipped` 不计入分母，没有已执行用例时为 `0.0`。
  这样跳过用例（例如未启用 judge 的反馈用例）不会造成虚假的通过率退化。
- `avg_score` 仅在至少有一条结果带 `score` 时出现（judge 分数或 RAG `recall@k`）。
- `latency_ms` 是整批评测的墙钟耗时。
- `output`：agent/tool 为模型返回的正文文本；RAG 为按排名的主 id 列表。
- `score` 字段只在有分数时出现；`error` 只在失败/异常/跳过说明时出现。

### RAG：recall@k、MRR 与命中数

给定 `expected.documents` 为相关文档/片段 id 集合 `R`，检索器返回按相关性排序的
结果列表（取 `top_k` 窗口）：

- `recall@k = |R ∩ top_k| / |R|`（`R` 为空时用例 skipped，不计算）。
- `MRR = 1 / rank(first relevant)`；`rank` 从 1 开始，前 `top_k` 中没有相关结果时为 `0`。
- `hits = |R ∩ top_k|`，即 top_k 内命中的相关文档数；写入 `recall@k` 检查的
  `detail`（同时包含 `recall@k` 数值、`hits`、`k` 与 `first_relevant_rank`）。
- 多个 `expected.documents` 去重后计算；检索结果项可以是字符串，也可以是包含
  `chunk_id` / `document_id` / `id` / `doc_id` 的对象，命中任意一个 id 都算匹配。

离线默认检索器（`OfflineLexicalRetriever`）：当 `EvalRunner` 未注入 retriever 时，
对用例自带的 `input.documents` 做大小写无关的词项重叠打分（英文/数字按词，中文按单字），
按得分降序、原始顺序稳定排序后返回前 `top_k`。它只是无网络演示/回归基线；真实知识库
评测请注入包装了 `agent_runtime.knowledge.retrieval.search` 的检索器，例如：

```python
from agent_runtime.knowledge.retrieval import search


class KnowledgeSearchRetriever:
    def __init__(self, session, kb_ids, settings, provider, reranker=None):
        self.session = session
        self.kb_ids = kb_ids
        self.settings = settings
        self.provider = provider
        self.reranker = reranker

    async def retrieve(self, query, *, top_k, case):
        chunks, _meta = await search(
            self.session,
            query,
            self.kb_ids,
            self.settings,
            self.provider,
            top_k=top_k,
            reranker=self.reranker,
        )
        return chunks
```

runner 同时支持同步/异步 `retrieve(query, top_k=..., case=...)`（或 `search`）方法或普通可调用对象；
若用例没有 `input.documents` 且未注入 retriever，用例会失败并提示语料/检索器缺失。

### LLM-as-judge

默认关闭。`--judge` 开启后，对所有 `kind=agent` 用例追加一条 `judge` 检查：

- 使用 `judge_gateway`（未注入时复用普通 `gateway`）调用 judge 提示词；提示词包含
  对话输入、候选回答、`metadata`（含反馈 `comment` / `bad_answer`）与确定性期望字段；
- 要求模型只返回 JSON：`{"score": 0.0-1.0, "reason": "..."}`；
- 解析较宽容（支持 ```json 代码块与前后说明文字），但严格校验：必须是 JSON 对象、
  `score` 必须是 0..1 的数字（拒绝布尔/字符串/越界）、`reason` 必须是字符串或缺失；
- `score >= --judge-threshold`（默认 `0.5`）时 `judge` 检查通过；低于阈值标记失败；
- 网关异常、非法 JSON、缺少/非法 `score` 一律标记 `failed` 并填写 `error`，`score` 为
  `null`，绝不静默通过；与确定性检查同时存在时，两者都通过才算用例通过。

## 基线比较与 CI 用法

1. 在稳定版本上生成基线报告，提交到仓库（或 CI artifact）：

```bash
uv run python -m evals.run --dataset evals/datasets/golden.jsonl --out eval-baseline.json
```

2. 改动后（换模型、改 prompt、调检索参数/rerank）运行并与基线比较：

```bash
uv run python -m evals.run --dataset evals/datasets/golden.jsonl \
  --out eval-report.json --compare eval-baseline.json
```

`compare` 字段包含：

- `baseline_pass_rate` / `current_pass_rate` / `pass_rate_delta`
- `baseline_avg_score` / `current_avg_score` / `avg_score_delta`（缺失时为 `null`）
- `new_failures`：新增失败用例 id（基线通过/跳过/不存在，当前失败）
- `fixed`：基线失败、当前通过的用例 id
- `status_changes`：共同用例的状态变化列表 `{id, baseline, current}`
- `regressed`：存在新增失败或 `pass_rate_delta < 0` 时为 `true`

CI 中可用 `--compare` 作为质量门禁：有新增失败或通过率下降时命令返回 `1`。如需先观察
一段时间，可加 `--allow-regression`（仍输出完整报告与差异）。没有基线时，任何失败用例
都会返回 `1`；`--dry-run` 可用于无 Key 环境校验数据集与离线 RAG 指标。

## 与变更 D（用户反馈导出）的衔接

变更 D 的管理员导出端点按 NDJSON 输出评测用例，字段与本工具直接兼容，示例：

```json
{
  "id": "feedback-45",
  "kind": "agent",
  "agent": "chat",
  "input": {
    "messages": [
      {"role": "user", "content": "退款需要什么条件？"},
      {"role": "assistant", "content": "旧回答..."},
      {"role": "user", "content": "那定制商品呢？"}
    ]
  },
  "expected": null,
  "metadata": {
    "source": "feedback",
    "rating": "down",
    "comment": "答案引用了错误文档",
    "session_id": "...",
    "message_id": 123,
    "feedback_id": 45,
    "created_at": "...",
    "bad_answer": "...被反馈的助手回答原文..."
  }
}
```

映射与使用要点：

- `kind` 固定为 `agent`，`agent` 取自被反馈会话的 `kind` / agent 名（日常会话为 `chat`，简历会话为 `resume`，示例使用 `chat`）；`input.messages` 是截至触发该回答的 user 消息为止的完整对话历史（不含被反馈的 assistant 回答本身），runner 会拼接对应 agent 的系统提示词后整段发给模型重放。
- 原始导出的 `expected` 为 `null`，因此不启用 judge 时该用例标记 `skipped`（不失败，也不拉低
  通过率）。管理员页面 `/feedback-regression` 可在浏览器中裁剪上下文、填写参考答案并选择
  `equals` / `contains` / `regex` 规则；只有旧回答失败且参考答案通过时才允许导出带 `expected`
  的 JSONL（同时保留 `metadata.bad_answer`，并写入 `metadata.reference_answer` /
  `metadata.regression_rule`），这类用例重跑时直接执行确定性断言，不会再 `skipped`。
- `metadata.bad_answer` 是当时被反馈的旧回答文本（不是候选回答）；`metadata.comment`
  是用户备注，`metadata.rating` 是点赞/点踩。启用 `--judge` 后，judge 提示词会把这
  些信息作为上下文，对模型新生成的候选回答打分：

```bash
uv run python -m evals.run --dataset feedback-export.jsonl \
  --out feedback-report.json --judge --judge-threshold 0.6
```

- 若希望做确定性回归（不依赖 judge），可通过管理员页面 `/feedback-regression` 人工填写参考
  答案与规则生成 `expected`（如 `{"equals": "ORD-057"}`、`{"contains": ["..."]}`、
  `{"regex": "..."}`），避免仅凭自由文本备注自动生成断言造成误判；也可以在导入前手工编辑
  `expected`，或为 `metadata` 写自定义检查脚本后调用 `EvalRunner`。
- 需要逐条比较旧回答时，可直接读取 `metadata.bad_answer`；报告中的 `output` 始终是
  本次重放的新回答。

## 已知限制

- agent/tool 用例只做一次 `gateway.chat` 调用（tool 用例读取返回的 `tool_calls`），
  不执行工具、不运行完整 LangGraph 图，也不写会话/运行记录或触发审批。
- CLI 默认从环境变量构造模型配置，不读取 Hub Server 管理页的模型配置或用量账本。
- LLM-as-judge 只作用于 `kind=agent`；tool/rag 不追加 judge。
- RAG 默认离线检索器只是词项重叠基线；真实向量/混合检索/重排需通过 retriever 注入。
- 评测按用例串行执行，便于脚本化假网关与稳定输出；暂不支持并发限流。
