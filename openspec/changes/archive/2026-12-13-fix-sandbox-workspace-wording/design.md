# Design

## Context

当前实现已经把 sandbox 的作用域统一为 `(user_id, workspace_id)`：

- `sandbox/docker_sandbox.py` 的 `Scope` 是 `tuple[int, str]`，映射键、容器名、labels 与清理都按工作区；
- `SandboxToolSource` 的请求体包含 `workspace_id`，`session_id` 只用于审计；
- 测试覆盖了同工作区跨会话复用、不同工作区隔离、按工作区删除容器。

需要修正的只是仍把“会话”当作隔离作用域或配额范围的文本。相关实现事实见 `proposal.md`。

## Goals / Non-Goals

**Goals:**

- 统一主 spec Purpose、部署注释、代码注释/错误文本中的隔离作用域措辞为“工作区”。
- 保留所有正确指代聊天会话的“会话”，避免误改 `session_id`、会话标题、process session 等概念。

**Non-Goals:**

- 不修改容器作用域、挂载路径、配额、生命周期或任何运行逻辑。
- 不重命名 `session_id`、`validate_session_id`、日志字段或数据库字段。
- 不改动历史记录（`openspec/changes/archive/`、`docs/superpowers/`）与正确的“旧会话作用域”迁移说明。

## Decisions

- **用语义分类而非全局替换。** 判定规则：
  - “会话”指聊天会话、`session_id`、会话标题、process session → 保留；
  - “会话”指隔离单元、容器、工作区根目录、工作区配额/总量/文件数 → 改为“工作区”。
  这样可以避免把“同一工作区的所有会话共享目录”这类正确描述误改。
- **Purpose 直接编辑主 spec，不走 delta。** OpenSpec 规定 Purpose 变更直接编辑 `openspec/specs/<capability>/spec.md`；requirements 已经按工作区描述，不需要 delta，因此 `.openspec.yaml` 使用 `skip_specs: true`。
- **错误文本可以改，测试断言不需要改。** 已确认两个 sandbox 测试文件没有断言这些具体错误字符串；改文本不改变行为契约。
- **保留历史迁移说明。** `docs/agent-framework.md`、`docs/operations.md` 中的“不保留旧会话作用域容器”是描述迁移历史，必须保留。

## Risks / Trade-offs

- [全局替换误伤聊天会话语义] → 按上述分类逐处审查，并在验收时用 grep 复核剩余“会话”的语境。
- [错误文本变化影响外部调用方] → 错误文本不是稳定 API，spec 只要求“可读错误”；测试仍覆盖 `ok=false` 与可读性。
- [主 spec Purpose 直接编辑与归档流程混淆] → 本 change 设置 `skip_specs: true`，归档时不产生 spec delta；Purpose 修正独立于归档同步。

## Migration Plan

无部署与数据迁移。按普通文本变更提交；如需回滚，直接 revert 对应提交。
