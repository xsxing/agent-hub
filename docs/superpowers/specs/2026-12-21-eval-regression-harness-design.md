# 变更 C：评测回归（Eval Regression Harness）设计

- 日期：2026-12-21
- 状态：待评审
- 可为独立目录/脚本，不依赖或改动线上运行时核心路径

## 1. 意图与原因

现有测试只验证代码行为，无法量化「换模型 / 改 prompt / 调检索参数 / 换 rerank」后回答质量是否退化。需要一个可重复执行的离线评测入口：读取 JSONL 用例，复用现有 agent/RAG 能力跑一遍，输出可比较的指标与报告；并支持从变更 D 导出的反馈 JSONL 用例。

## 2. 目标

- 新增 `evals/` 包与命令行入口（如 `uv run python -m evals.run --dataset <jsonl> --out <report.json> [--compare <baseline.json>]`）：
  - 读取 JSONL 用例（每行一个 JSON 对象）；
  - 支持 `kind`：
    - `agent`：走现有 agent 运行时或 LLM 调用回答 `input.messages`；支持确定性断言与可选 LLM-as-judge；
    - `tool`：给定工具定义与 input，断言模型选择的工具名/参数包含期望（可通过 gateway 的 tool_calls）；
    - `rag`：对知识库检索/重排做离线评测，计算 recall@k、MRR、命中数（可直接调用现有 `knowledge.retrieval` 的检索函数，使用测试库/内存数据或指定数据集；避免联网依赖）。
  - 用例 schema（与 D 对齐）：
    ```json
    {
      "id": "string",
      "kind": "agent|tool|rag",
      "agent": "可选 agent 名",
      "input": {"messages": [{"role": "user", "content": "..."}], "query": "可选"},
      "expected": {
        "contains": ["..."],
        "regex": "...",
        "equals": "...",
        "tool_name": "...",
        "arguments_include": {"k": "v"},
        "documents": ["doc-id-or-chunk..."],
        "keywords": ["..."]
      },
      "metadata": {}
    }
    ```
    所有 expected 字段可选；agent 用例若无确定性字段，可用 `--judge` 启用 LLM-as-judge（judge prompt 返回 JSON `{score: 0-1, reason}`，用可注入 gateway/config；未启用 judge 时该类用例标记 skipped 而非失败）。
  - 报告 JSON：`{summary: {total, passed, failed, skipped, pass_rate, avg_score?, latency_ms?}, results: [{id, kind, status, score?, checks: [{name, passed, detail}], output, error?}]}`；
    - `--compare baseline.json` 输出逐用例/汇总差异（通过率、平均分变化、新失败/修复用例列表），exit code 非 0 当存在新增失败或通过率下降（可配置 `--allow-regression`? 默认严格）。
  - 支持 `--limit N`、`--filter` 子集运行；不依赖真实网络时可通过注入 fake gateway（测试用）；CLI 正常路径使用环境配置的标准 gateway（复用 `agent_runtime` 现有 `LitellmGateway` / `build_llm_gateway_model` 或直接 `LLMGateway.chat`）。
  - 提供至少一份示例 golden 数据集 `evals/datasets/example.jsonl`（含 agent/tool/rag 各几条，标注为示例）。
  - 文档 `docs/evals.md`（中文）说明数据集格式、CLI 用法、指标定义、CI 用法、与反馈导出（D）的衔接。
- 单元测试 `tests/test_evals.py`：
  - 用例加载/校验（非法行报错）；
  - 确定性检查（contains/regex/equals/tool_name/arguments_include）通过/失败；
  - RAG recall@k/MRR 计算正确；
  - 报告生成、--compare 检测退化并返回非 0；
  - 使用 FakeGateway 跑通 agent/tool 用例（不联网）；
  - LLM judge 路径用 fake judge 响应测试（含非法 JSON 降级/标记失败）。

## 3. 非目标

- 不修改线上 agent 运行时行为（如必须复用可做小范围辅助，但优先只读调用）；
- 不做在线评估/实时监控（B 负责监控）；
- 不强制要求外网或真实模型 Key 才能跑单元测试；
- 不引入大型评测框架依赖（尽量标准库 + 现有项目依赖；如需可加轻量依赖但需更新 pyproject/requirements）。

## 4. 设计要点

- 目录建议：
  - `evals/__init__.py`
  - `evals/schema.py`（用例/结果 dataclass + JSON 校验）
  - `evals/checks.py`（确定性断言 + RAG 指标函数）
  - `evals/runner.py`（执行器，接受可注入 gateway/retriever 依赖）
  - `evals/run.py`（`python -m evals.run` CLI）
  - `evals/datasets/example.jsonl`
- RAG 指标：
  - 用例 expected.documents 给出相关文档/片段 id 列表；实际检索输出 ranked id 列表（top_k）；
  - `recall@k = |relevant ∩ top_k| / |relevant|`（relevant 为空按 skipped/失败说明）；
  - `MRR = 1 / rank(first relevant) `，无命中为 0。
- Agent runner：把 `input.messages` 最后一条 user 作为输入，调用 gateway `chat`（带 agent 可选 system prompt 从现有 agent 注册表取，`--agent` 或用例 agent 字段，默认 `chat`）；不写库、不触发审批；工具用例把 `tools` 定义传给 gateway，读取返回 `tool_calls`。
- 检查匹配：`contains` 全部包含才算通过；`regex` 使用 `re.search`；`tool_name` 精确匹配 `tool_calls[0].name`；`arguments_include` 断言子集。
- Judge：默认关闭；`--judge` 开启后对无确定性断言或全部 agent 用例追加 judge 评分；judge 失败标记 error/skipped 不伪装通过。
- 输出稳定排序（按 id），便于 diff 与 compare。

## 5. 测试与验证

- `uv run pytest tests/test_evals.py -v` 全绿；
- CLI 用 Fake 注入的测试或对 example 数据集执行 `--dry-run`/mock 演示可运行（无 Key 时不联网）；
- ruff/mypy/basedpyright 通过（仓库 pre-commit 会跑）；文档更新 `docs/evals.md`；如需列目录可更新 README 链接（可选）。
