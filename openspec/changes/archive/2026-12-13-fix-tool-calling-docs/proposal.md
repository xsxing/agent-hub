# Proposal

## Why

`docs/agent-framework.md` 与 `docs/api-reference.md` 在"工具调用"这一主线上存在会让读者误解运行逻辑的问题：Tool Bridge 的 `McpClient` 同步/异步方法描述与代码相反，代码中不存在的方法出现在示例里，`agent-runtime` 规范标题残留了实际不存在的 "MCP 直连" 来源；同时主文档只描述工具执行的传输链路，没有说明模型通过 function calling（`tool_calls`）发起工具调用、运行时执行并回填这一关键步骤。读者光看流程文档，容易把工具误读为应用侧的固定逻辑，而不是模型自主选择的动作。

## What Changes

- 在 `docs/agent-framework.md` 增加 §3.0「工具调用（function calling）」：说明模型只决定调用哪个工具与参数、运行时负责执行与回填，并给出工具定义、`tool_calls`、工具结果回填的形状与一条时序描述。
- 修正 `docs/agent-framework.md`：
  - §3.1 的 `model` / `execute_tools` 节点标注，体现"模型可能返回 `tool_calls`、执行后回填"。
  - §3.2 的 `McpClient` 方法名改为实际存在的 `alist_tools` / `acall_tool`。
  - 把"工具调用统一经 Tool Bridge"改为"业务工具的执行统一经 Tool Bridge；工作区工具经 sandbox"。
  - 补全 resume agent 链路中缺失的 Tool Bridge 一跳。
- 修正 `docs/api-reference.md`：
  - 删除"同步 `list_tools` / `call_tool` 复用池、异步 `alist_tools` / `acall_tool` 不走池"的错误描述，改为"`McpClient` 仅提供异步方法，二者均复用进程内会话池"。
  - 把示例中的 `client.list_tools(...)` / `client.call_tool(...)` 改为 `await client.alist_tools(...)` / `await client.acall_tool(...)`。
- 在 `docs/architecture.md` 的流程段落补充指向 §3.0 的一句说明，避免两处各写一套。
- 统一术语：模型侧称"工具调用（tool_calls / function calling）"，应用侧称"工具执行"；MCP 统一用"MCP 服务端 / MCP 工具"。
- 修正 `openspec/specs/agent-runtime/spec.md` 中"工具绑定支持静态、REST 代理与 MCP 直连来源"的 requirement 名称，去掉不存在的 "MCP 直连"，与正文的两种来源和实际实现一致。
- 不修改任何运行时代码、接口、依赖或行为。

## Capabilities

### New Capabilities

无。本 change 不引入新的系统行为。

### Modified Capabilities

- `agent-runtime`: 修正"工具绑定支持静态、REST 代理与 MCP 直连来源"这一 requirement 的名称，删除不存在的 "MCP 直连" 来源；正文所描述的静态定义与经 Tool Bridge 的 REST 代理两种来源、allow/deny、去重与稳定排序规则均不变。

## Impact

- 文档：`docs/agent-framework.md`、`docs/api-reference.md`、`docs/architecture.md`，必要时同步 `README.md` 的一行表述。
- 规范：`openspec/specs/agent-runtime/spec.md`（通过 delta 修正 requirement 名称）。
- 代码、接口、环境变量、依赖、部署配置与运行时行为：无变化。
- 风险：文档中其他位置可能仍把"工具调用"当作执行链路的同义词；本次只统一运行流程相关章节，其余位置保持现状，避免扩大改动面。
