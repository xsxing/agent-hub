# Tasks

## 1. 审计

- [x] 1.1 审计四个后端包中的测试替身、`pytest`/`unittest` 导入与 `tests` 导入，确认 `FakeGateway`、`FakeEmbeddingProvider`、`InMemoryMemoryStore` 为仅测试使用；验证 `grep` 结果显示生产代码不引用 `tests`、不导入 `pytest`。

## 2. 迁移替身

- [x] 2.1 新增 `tests/fakes.py`，迁入 `FakeScriptItem` / `FakeGateway`、`FakeEmbeddingProvider` / `_hash_vector`、`InMemoryMemoryStore`；验证该文件可被测试包导入。
- [x] 2.2 从 `agent-runtime/agent_runtime/framework/llm.py` 删除 `FakeGateway` / `FakeScriptItem` 并更新模块说明；验证 `basedpyright` 与 `mypy` 通过。
- [x] 2.3 从 `agent-runtime/agent_runtime/knowledge/embeddings.py` 删除 `FakeEmbeddingProvider` / `_hash_vector` 及无用导入；验证 `basedpyright` 与 `mypy` 通过。
- [x] 2.4 从 `agent-runtime/agent_runtime/memory/store.py` 删除 `InMemoryMemoryStore`，并从 `agent_runtime.memory` 的导入与 `__all__` 中移除；验证 `uv run python -c "import agent_runtime.memory as m; assert 'InMemoryMemoryStore' not in m.__all__"` 通过。

## 3. 更新测试导入

- [x] 3.1 将所有使用 `FakeGateway` 的测试改为 `from tests.fakes import FakeGateway`；验证 `grep -rn "from agent_runtime.framework.llm import .*FakeGateway" tests` 无结果。
- [x] 3.2 将所有使用 `FakeEmbeddingProvider` 的测试改为 `from tests.fakes import FakeEmbeddingProvider`；验证 `grep -rn "from agent_runtime.knowledge.embeddings import .*FakeEmbeddingProvider" tests` 无结果。
- [x] 3.3 将使用 `InMemoryMemoryStore` 的测试改为 `from tests.fakes import InMemoryMemoryStore`；验证 `grep -rn "from agent_runtime.memory import .*InMemoryMemoryStore" tests` 无结果。

## 4. 验证

- [x] 4.1 运行 `uv run ruff check .`、`uv run basedpyright`、`uv run mypy`，确认全部退出码为 0。
- [x] 4.2 运行 `uv run pytest -q`，确认全量测试通过（1257 passed），迁移未改变运行时行为。
- [x] 4.3 运行 `uv run pre-commit run --all-files`，确认文件卫生、格式、类型检查全部通过。
