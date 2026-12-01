# Design

## Context

- `chat` preset 当前是 `ToolBinding()`,没有工具;`resume` 只有简历 REST 工具;两者的 `workspace_tools` 默认为 false。
- `general/planner/executor` 已设置 `workspace_tools=True`;全局开关打开时通过 sandbox 执行 Terminal/FileEditor/Glob/Grep。
- `agent-workspace` 规格当前明确禁止 chat/resume 启用工作区工具;用户要求打开这个限制。
- 远端 `.env` 已设置 `AGENT_WORKSPACE_TOOLS_ENABLED=true`,sandbox 服务健康。

## Goals / Non-Goals

**Goals:**

- chat/resume 在全局开关打开时可使用工作区工具创建/修改文件,用户可在工作区文件抽屉下载。
- 工具仍受 sandbox 隔离、路径/配额、命令超时、输出截断、审批与资源限制约束。
- 无工作区工具时行为完全不变(全局默认关闭)。

**Non-Goals:**

- 不改变 sandbox 安全参数或审批策略。
- 不新增文件 API 或数据库字段。
- 不默认开启全局工作区工具;仍需管理员显式设置 `AGENT_WORKSPACE_TOOLS_ENABLED=true`。

## Decisions

### D1 chat/resume 显式启用 workspace_tools

- `chat.py` 的 `AgentSpec` 增加 `workspace_tools=True`。
- `resume.py::make_agent` 增加 `workspace_tools=True`;简历 REST 工具与工作区工具并存。
- 理由:与 general/planner/executor 机制一致;全局开关仍能整体关闭。
- 备选:只为 chat 加窄文件工具 → 用户明确选择完整工具;放弃。

### D2 注入工作区提示词

- `_agent_with_workspace` 在 `build_workspace_source` 返回非空时,把一段工作区说明追加到 agent 的 system prompt:
  “当前会话有独立工作区。你可以使用可用的工作区工具(terminal/file_editor/glob/grep)创建、读取或修改文件、执行命令;用户要求生成文件时,把内容写入工作区并告知文件路径。工具调用可能触发审批。”
- 只在工具源存在时注入,避免全局关闭时提示不存在的工具。
- 理由:chat/resume 的系统提示词原本没有工具说明,注入可提高模型使用工具的意愿。

### D3 安全与审批不变

- 工具仍由 sandbox 容器执行(`--network none`、只读根、非 root、cap-drop、资源限制);工作区路径与配额不变。
- 写/破坏性工具仍按现有审批策略触发用户确认;chat/resume 不绕过审批。
- 风险:聊天/简历 agent 获得终端能力,安全面扩大到与 general 相同;只在受信任部署开启全局开关。

## Risks / Trade-offs

- [chat/resume 获得终端能力] → 保持全局默认关闭、sandbox 隔离与审批;文档明确安全边界。
- [模型不主动使用工具] → 注入工作区提示词;用户明确要求创建文件时模型更容易调用 file_editor/terminal。
- [旧测试断言 chat 无工作区工具] → 更新 gating 测试与文档;新增 chat/resume 启用场景。
- [工作区工具依赖 sandbox] → sandbox 不可达时工具返回错误,普通对话继续(既有降级)。

## Migration Plan

1. 无数据库/接口迁移;部署 agent-runtime。
2. 远端保持 `AGENT_WORKSPACE_TOOLS_ENABLED=true`,重启后 chat/resume 即可使用工作区工具。
3. 浏览器验证:在 `/chat` 让 agent 创建文件 → 审批 → 工作区文件出现并可下载。
4. 回滚:回退应用或关闭全局开关即可恢复原行为。

## Open Questions

（无。）
