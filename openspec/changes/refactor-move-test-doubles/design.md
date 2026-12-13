# Design

## Context

- 生产包分别为 `hub-server/hub_server`、`tool-bridge/tool_bridge`、`agent-runtime/agent_runtime`、`sandbox`；测试统一放在根 `tests/`，且 `tests/` 是包（存在 `tests/__init__.py`），已有 `from tests.asgi_utils import ...` 的先例。
- 审计方法：搜索生产目录中的 `Fake/Stub/Mock/Dummy` 类、`pytest`/`unittest` 导入、生产代码对 `tests` 的导入，以及“测试用/测试与本地”注释。
- 审计结果：3 处仅测试使用的实现（见下）；另有 2 处看似测试相关、但属于生产逻辑，保留不动。

## Goals / Non-Goals

**Goals:**

- 生产模块只包含协议、真实实现与生产 fallback，不包含测试替身。
- 测试替身集中在一个明确的测试支持模块中，导入路径统一。
- 不改变运行时行为，全量测试与静态检查保持通过。

**Non-Goals:**

- 不重构测试用例本身，不改变测试覆盖范围。
- 不把 `tests/` 纳入 basedpyright 检查范围（仍作为后续可选项）。
- 不调整 `WebSearchToolSource` 的依赖注入方式。

## Decisions

### 1. 统一放到 `tests/fakes.py`

- 决策：`FakeGateway`、`FakeEmbeddingProvider`、`InMemoryMemoryStore` 及其私有辅助 `FakeScriptItem`、`_hash_vector` 集中到 `tests/fakes.py`。
- 理由：三者都是测试支持代码，数量少；单文件便于查找和复用，且与现有 `tests/asgi_utils.py` 的布局一致。
- 备选方案：
  - 每个替身一个文件：文件数量增多，收益有限。
  - 放到 `agent_runtime/testing/`：仍会随生产包发布，没有解决边界问题。

### 2. 保留 `InMemoryMemorySettingsStore`

- 决策：不迁移 `InMemoryMemorySettingsStore`。
- 理由：`build_settings_store()` 在自定义 `MemoryStore` 没有 `raw` `BaseStore` 时会退化为该实现，属于生产 fallback，不是测试替身。

### 3. 保留 `WebSearchToolSource(provider=...)`

- 决策：不修改该构造参数。
- 理由：它是依赖注入/扩展点；测试会利用它注入 provider，但生产代码也可以用它覆盖解析结果，不属于“测试类混入生产”。

### 4. 导入更新与验证

- 决策：测试统一 `from tests.fakes import ...`；生产模块删除替身及无用导入。
- 理由：一个明确的测试支持入口，避免测试继续依赖生产模块的偶然导出。
- 验证：`uv run basedpyright`、`uv run mypy`、`uv run ruff check .`、`uv run pytest -q` 全部通过；`InMemoryMemoryStore` 不再出现在 `agent_runtime.memory.__all__`。

## Risks / Trade-offs

- [测试导入遗漏] → 全量 pytest 会立即暴露 `ImportError`；本次 1257 个用例通过。
- [替身与协议漂移] → `tests/fakes.py` 仍实现 `LLMGateway` 协议所需的 `chat` / `stream_chat`；后续协议变化时需同步更新该文件。
- [测试代码不在 basedpyright 范围] → 本次不扩大检查范围；如需覆盖，可在后续变更中把 `tests/` 加入 `[tool.basedpyright].include`。

## Migration Plan

1. 新增 `tests/fakes.py`，迁入三个替身与辅助函数。
2. 从生产模块删除替身及相关导入/导出。
3. 更新测试导入。
4. 运行 basedpyright、mypy、ruff、全量 pytest。
5. 回滚：还原本次提交即可，无运行时或数据迁移影响。
