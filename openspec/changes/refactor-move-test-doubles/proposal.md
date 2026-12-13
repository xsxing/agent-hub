# Proposal

## Why

`agent-runtime` 的生产模块里混入了仅测试使用的替身实现，导致测试需求反向影响生产代码签名：例如为了让测试直接向 `FakeGateway.script` 追加 `(content, tool_calls)` 二元组，之前不得不修改生产模块中的类型注解。审计四个后端包后确认有 3 处同类问题，适合统一迁到 `tests/`，让生产模块只保留协议与真实实现。

## What Changes

- 把 `FakeGateway` / `FakeScriptItem` 从 `agent-runtime/agent_runtime/framework/llm.py` 迁到 `tests/fakes.py`。
- 把 `FakeEmbeddingProvider` / `_hash_vector` 从 `agent-runtime/agent_runtime/knowledge/embeddings.py` 迁到 `tests/fakes.py`。
- 把 `InMemoryMemoryStore` 从 `agent-runtime/agent_runtime/memory/store.py` 迁到 `tests/fakes.py`，并从 `agent_runtime.memory` 的公开导出中移除。
- 更新约 25 个测试文件的导入来源，统一改为 `from tests.fakes import ...`。
- 生产模块不保留这些替身；不改变任何运行时行为、接口或依赖。
- 保留确实属于生产逻辑的 `InMemoryMemorySettingsStore`（`build_settings_store` 的 fallback）与 `WebSearchToolSource(provider=...)`（依赖注入扩展点）。

## Capabilities

### New Capabilities

- 无。该变更只移动测试替身、调整测试导入，不改变可观察行为；按 OpenSpec 约定设置 `skip_specs: true`。

### Modified Capabilities

- 无。

## Impact

- 生产代码：`framework/llm.py`、`knowledge/embeddings.py`、`memory/store.py`、`memory/__init__.py` 删除测试替身及对应导出。
- 测试代码：新增 `tests/fakes.py`，约 25 个测试文件调整导入。
- 行为：无变化；`uv run pytest -q` 1257 个用例通过。
