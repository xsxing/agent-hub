# Proposal

## Why

用户在 `/chat` 让聊天 agent 创建一个文件,但 `chat` preset 没有工作区工具,只能回复“无法生成可下载文件”。`resume` 同样没有工作区工具。平台已有工作区、sandbox 与文件浏览,用户期望聊天/简历 agent 也能把内容落到当前工作区并下载。

## What Changes

- `chat` 与 `resume` preset 设置 `workspace_tools=True`;工具仍由全局 `AGENT_WORKSPACE_TOOLS_ENABLED` 控制,默认关闭。
- 有工作区工具时,向模型系统提示词注入工作区使用说明(可创建/读取/修改文件、执行命令,文件会出现在会话工作区)。
- 修改 `agent-workspace` 规格:移除“聊天与简历 agent MUST NOT 启用工作区工具”的限制,允许 chat/resume 按配置启用;默认仍由全局开关关闭。
- **安全面变化**:开启后 chat/resume 与 general/planner/executor 一样可调用 Terminal/FileEditor/Glob/Grep;仍受 sandbox 隔离、路径/配额、审批与资源限制约束。
- 更新文档与测试。

## Capabilities

### New Capabilities

（无。）

### Modified Capabilities

- `agent-workspace`: 工作区工具启用范围扩展到 chat/resume(按配置),原“聊天与简历 MUST NOT 启用”的约束移除。

## Impact

- 后端 `agent-runtime`: `framework/presets/chat.py`、`resume.py`、`app.py::_agent_with_workspace`(提示词注入)。
- 规格/文档: `agent-workspace`、README、`docs/agent-framework.md`。
- 测试: 工作区工具 gating/API/agent 测试更新。
- 数据/API: 无 schema、无接口变化;仍由 `AGENT_WORKSPACE_TOOLS_ENABLED` + agent `workspace_tools` 双重控制。
