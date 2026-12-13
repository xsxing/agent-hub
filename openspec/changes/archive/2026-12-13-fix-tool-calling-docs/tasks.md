# Tasks

## 1. 修正与代码相反的事实描述

- [x] 1.1 修改 `docs/api-reference.md` 中 `McpClient` 的会话复用说明：删除"同步 `list_tools` / `call_tool` 复用池、异步 `alist_tools` / `acall_tool` 不走池"的对比，改为"`McpClient` 仅提供异步方法 `alist_tools` / `acall_tool`，两者均复用进程内会话池"；验证：`grep -n "同步 \`list_tools\`" docs/api-reference.md` 无结果，且描述与 `tool-bridge/tool_bridge/client.py`、`pool.py` 一致。
- [x] 1.2 修改 `docs/api-reference.md:75-82` 的代码示例：`client.list_tools(...)` / `client.call_tool(...)` 改为 `await client.alist_tools(...)` / `await client.acall_tool(...)`；验证：示例中的方法名在 `tool-bridge/tool_bridge/client.py` 中存在，且示例按 async 语义书写。
- [x] 1.3 修改 `docs/agent-framework.md:126`：`McpClient` 的"异步方法（`list_tools` / `call_tool`）"改为"异步方法（`alist_tools` / `acall_tool`）"；验证：`grep -n "异步方法（\`list_tools\`" docs/agent-framework.md` 无结果，且与 `docs/api-reference.md` 的描述不矛盾。

## 2. 补全 function calling 与运行流程

- [x] 2.1 在 `docs/agent-framework.md` 的 §3 开头新增 §3.0「工具调用（function calling）」：说明模型只决定调用哪个工具与参数、运行时执行并回填，给出工具定义、`tool_calls`、`tool_result` 的形状与一段时序描述，并链接 `openspec/specs/agent-llm-gateway/spec.md` 作为正式契约；验证：章节包含上述四要素，且没有复制规范中的 MUST 条款。
- [x] 2.2 更新 `docs/agent-framework.md` §3.1 与 `docs/architecture.md` 的流程图节点标注：`model` 标注为"带 tools 调 LLM，可能返回 `tool_calls`"，`execute_tools` 标注为"执行模型请求的工具并回填"；验证：两处流程图都出现 `tool_calls` 与"回填"，且节点顺序不变。
- [x] 2.3 修改 `docs/agent-framework.md:93`：把"工具调用统一经 Tool Bridge"改为"业务工具的执行统一经 Tool Bridge；工作区工具经 sandbox 执行"；验证：`grep -n "工具调用统一经 Tool Bridge" docs/agent-framework.md` 无结果，且表述与 §3.2 的工作区链路一致。
- [x] 2.4 补全 `docs/agent-framework.md` §3.2 resume agent 链路：在 `client REST` 与 `server /mcp` 之间补上 Tool Bridge（`client REST → Tool Bridge → server /mcp`）；验证：链路图不再暗示 runtime 直连 `/mcp`。

## 3. 统一运行流程术语

- [x] 3.1 在 §3.0 明确术语约定：模型侧称"工具调用（tool_calls / function calling）"，应用侧称"工具执行"；验证：术语约定小节存在，且两个词的含义与 §3.1/§3.2 用法一致。
- [x] 3.2 检查并修正运行流程章节中把执行链路称为"工具调用"的句子（`docs/agent-framework.md` §3.1/§3.2、`docs/architecture.md`「工具与编排流程」）；验证：逐条 `grep -n "工具调用" docs/agent-framework.md docs/architecture.md`，每条都能明确归入"模型侧调用"或已改为"工具执行"。
- [x] 3.3 如 `README.md` 有对应表述，补一行"模型通过 function calling 自主选择工具"；验证：README 该行存在且未新增重复段落；若 README 无可改处，记录"不适用"并跳过。

## 4. 规范与最终检查

- [x] 4.1 确认 `specs/agent-runtime/spec.md` delta 的 RENAMED 来源名称与主 spec 完全一致；验证：`openspec validate fix-tool-calling-docs --strict` 通过，且 `grep -n "MCP 直连" openspec/specs/agent-runtime/spec.md` 的输出与 delta 的 FROM 行逐字一致（主 spec 在归档前保留旧名，归档时替换）。
- [x] 4.2 全量检索残留错误措辞；验证：`grep -rn "list_tools\|call_tool" docs/agent-framework.md docs/api-reference.md` 的结果均带 `a` 前缀或属于路由处理器语境；`grep -rn "MCP 直连" docs` 无结果，delta 中只出现在 FROM 行。
- [x] 4.3 复核改动范围；验证：`git status --short` 与 `git diff --stat` 只包含 `README.md`、`docs/*.md`、`openspec/changes/fix-tool-calling-docs/*`，不含运行时代码；主 spec 在归档前不变。

## Workflow follow-up

- 评审通过后归档该 change，让 OpenSpec 把 RENAMED delta 同步到主 spec。
- 归档后复查 `openspec/specs/agent-runtime/spec.md` 的 requirement 名称已更新。
