# Design

## Context

本次是文档与规范文本修正，不涉及运行时行为。相关事实以代码为准：

- `tool-bridge/tool_bridge/client.py` 的 `McpClient` 只提供异步方法 `alist_tools` / `acall_tool`，两者都经 `tool_bridge.pool.McpConnectionPool.run`，不存在同步的 `list_tools` / `call_tool`。
- `agent-runtime` 的工具来源实际为静态定义与经 Tool Bridge 的 REST 代理；没有直连 Hub Server `/mcp` 的工具源。
- 模型侧的工具调用由 `agent-llm-gateway` 规范约束（OpenAI function calling 格式），主文档未展开。

## Goals / Non-Goals

**Goals:**

- 让只读 `docs/agent-framework.md` / `docs/architecture.md` 的读者能看出：工具调用由模型通过 `tool_calls` 发起，运行时执行并回填。
- 修正与代码相反或不存在的方法名、同步/异步描述和示例。
- 统一运行流程章节的术语：模型侧"工具调用"、应用侧"工具执行"。
- 修正 `agent-runtime` 规范中不存在的 "MCP 直连" 来源名称。

**Non-Goals:**

- 不重写所有文档中的"工具调用"措辞，只覆盖运行流程相关章节。
- 不修改运行时代码、Tool Bridge、MCP 服务端或任何行为。
- 不整理 `openspec/changes/archive/` 与 `docs/superpowers/` 下的历史记录；历史文档保持原样。

## Decisions

- **在 `docs/agent-framework.md` 新增 §3.0，而不是改写 §3.1/§3.2 的全部内容。** §3.0 只讲模型侧契约（工具定义、`tool_calls`、结果回填、循环终止），§3.1/§3.2 保持"请求流程/传输链路"的定位，并各自补一句指向 §3.0。这样避免把流程文档改成协议文档。
- **代码是事实来源，文档按代码修正。** `McpClient` 描述统一为"仅异步方法 `alist_tools` / `acall_tool`，均复用进程内会话池"；示例改为 `await` 调用。备选方案是保留同步接口并补代码实现，但那会扩大为行为变更，不符合本次范围。
- **"工具调用"与"工具执行"二分。** 模型返回 `tool_calls` 的过程称"工具调用（tool_calls / function calling）"；运行时经 Tool Bridge 或 sandbox 实际执行并回填称"工具执行"。只在运行流程章节应用，避免全仓库大改。
- **规范名称修正用 RENAMED delta，不直接改主 spec。** 这样 `openspec validate` 可校验，归档时由 OpenSpec 同步到主 spec。
- **README 只做一行级修正（可选）。** 若 README 已有相关表述则补"通过 function calling 自主选择工具"；否则不动，避免为一致性引入新重复。

## Risks / Trade-offs

- [其他章节仍把"工具调用"当执行链路] → 在 §3.0 开头给出术语约定，并只承诺运行流程章节的一致性。
- [§3.0 与 `agent-llm-gateway` 规范重复] → §3.0 只给形状与流程，正式契约用链接指向规范，不复制 MUST 条款。
- [修正后的示例与旧读者记忆冲突] → 在 `docs/api-reference.md` 保留一句"旧同步方法已不存在"，减少误用。
- [历史文档仍含旧说法] → 明确 Non-Goal，避免读者把 archive/superpowers 当现行文档。

## Migration Plan

无部署与数据迁移。按普通文档变更提交；如需回滚，直接 revert 对应提交即可。
