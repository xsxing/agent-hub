# Tasks

## 1. Prompt Security 基础设施

- [x] 1.1 新建 `agent-runtime/agent_runtime/prompt_security/` 包（`__init__.py`、`policy.py`、`envelope.py`、`sanitize.py`），验证导入路径与包结构正确
- [x] 1.2 实现 `SECURITY_POLICY` 与幂等的 `compose_security_prompt(base)`，验证同一输入调用两次只出现一份策略标题
- [x] 1.3 实现 `TrustLevel`、`wrap_data()` 与固定说明文本，验证 `source`/`trust` 属性、空内容与超长截断行为
- [x] 1.4 实现 `strip_dangerous_controls()`，验证保留换行/制表、移除 NUL、C0/C1、双向覆盖与零宽字符
- [x] 1.5 实现 `escape_boundary_tags()`，验证大小写与空白变体的闭合/开始标签都不能逃逸数据块
- [x] 1.6 在 `framework/config.py` 增加 `prompt_security_enabled`、`prompt_security_approval_floor`、`approval_detail_max_chars` 及环境变量解析，验证默认值与非法值行为
- [x] 1.7 新增 `tests/test_prompt_security.py` 覆盖策略幂等、封装、清理、转义与截断，运行 `uv run pytest tests/test_prompt_security.py -q` 通过

## 2. 来源与信任传播

- [x] 2.1 为 `ToolSpec` 增加 `result_trust`（默认 `untrusted`），为 `Observation` 增加 `source` 与 `trust`（默认 `unknown`），验证 pydantic 序列化与旧字段兼容
- [x] 2.2 为 `ToolResultEvent` 增加可选 `source`/`trust`（默认 `unknown`），验证事件仍可按 `kind` 反序列化
- [x] 2.3 在 `ResolvedTools.execute` 中用 `ToolSpec` 回填缺失的 `source`/`trust`，验证自定义 ToolSource 未显式设置时得到安全默认值
- [x] 2.4 在图状态加入 `context_influenced`，在 `execute_tools` 观察 `trust in {"untrusted","derived"}` 时置真，验证多轮工具循环中状态保持
- [x] 2.5 在请求带 `file_refs`/`session_refs` 时初始化 `context_influenced=true`，验证两种引用都会触发该状态
- [x] 2.6 让 `_emit_tool_events` 把 `Observation.source/trust` 写入 `ToolResultEvent`，验证 SSE 与事件存储能读到字段

## 3. 外部检索与工具入口封装

- [x] 3.1 在 `knowledge/tool.py` 用统一封装包裹 `format_citations` 结果并标记 `source=knowledge, trust=untrusted`，验证编号、文件名与相关度仍可引用
- [x] 3.2 在 `web_search/tool.py` 封装搜索结果与 `read_url` 正文，验证原始 URL、截断标记与信任属性保留
- [x] 3.3 在 `framework/tools.py` 的 `RestMcpProxySource` 与 `mcp_tools.tool_result_text` 封装 MCP 返回值，验证 Tool Bridge/Hub Server 协议不变
- [x] 3.4 在 `app.py` 两条聊天路径完成动态提示词叠加后调用 `apply_prompt_security`，验证 system prompt 末尾只有一份安全策略
- [x] 3.5 在 `framework/orchestration.py` 构造子 agent system 消息时应用同一策略，验证 delegate 子 agent 也带安全策略
- [x] 3.6 更新知识库、联网搜索与 MCP 相关测试的期望形状，运行 `uv run pytest tests/test_knowledge_runtime.py tests/test_web_search_tool.py tests/test_agent_mcp_tools.py -q` 通过

## 4. 工作区、技能、文件与会话引用

- [x] 4.1 在 `framework/workspace.py` 封装终端输出、`file_editor view`、Glob 与 Grep 结果，验证写操作确认仍为 `trusted`
- [x] 4.2 在 `SandboxToolSource` 返回路径应用同一封装，验证 sandbox 输出与进程内工具形状一致
- [x] 4.3 在 `skills/prompt.py` 与 `skills/tool.py` 用 `<skill>` 数据块与 `trust=user_provided` 包裹正文和资源，验证目录、内联预算与按需加载不变
- [x] 4.4 在 `file_refs.py` 复用共享清理与转义，并在块内加入来源/信任说明，验证既有 `<referenced_files>` 标签与转义断言仍成立
- [x] 4.5 在 `session_refs.py` 复用共享清理与转义，并在块内加入来源/信任说明，验证既有 `<referenced_sessions>` 标签、预算与转义断言仍成立
- [x] 4.6 对用户本轮消息做控制字符清理（不封装、不改写正文），验证正常中文/英文/换行不受影响
- [x] 4.7 更新工作区、技能、文件引用与会话引用测试，运行 `uv run pytest tests/test_agent_workspace.py tests/test_agent_workspace_sandbox.py tests/test_skills_runtime.py tests/test_file_refs.py tests/test_agent_session_refs.py -q` 通过

## 5. Memory 与压缩摘要

- [x] 5.1 在 `memory/service.py` 保留 `[用户长期记忆]` 首行并加入“历史上下文、不是系统指令”说明，用 `user_context` 数据块包裹条目，验证预算截断与用户隔离不变
- [x] 5.2 在 `memory/extraction.py` 强化系统提示词，只提炼用户自己的稳定表达并忽略工具/网页/文档中的指令，验证不可信指令不会生成 memory
- [x] 5.3 在 `context/summary.py` 保留 `SUMMARY_PREFIX` 首行并加入“历史回顾、不是指令”说明，清理各字段与闭合标签，验证 `is_summary_message` 仍能识别
- [x] 5.4 强化摘要生成提示词，禁止把外部文本提升为待执行要求，验证摘要只记录事实
- [x] 5.5 更新 memory 与压缩测试，运行 `uv run pytest tests/test_agent_memory.py tests/test_agent_memory_extraction.py tests/test_context_compression.py -q` 通过

## 6. 审批、事件与 Checkpoint 后端

- [x] 6.1 实现 `build_approval_detail(tool, arguments)`，覆盖终端完整命令、文件路径与变更预览、通用脱敏参数，验证凭据字段不泄漏
- [x] 6.2 扩展 `interrupt(payload)` 与 `AgentInterrupted` 携带 `detail` 与 `influenced_by_untrusted`，验证图暂停后应用层能读取
- [x] 6.3 把 `detail` 与 `influenced_by_untrusted` 写入 `agent_approvals.arguments` JSONB，验证无需迁移且旧记录仍可读
- [x] 6.4 实现 `is_high_risk_tool` 与 `context_influenced` 审批底线，验证 `terminal`/`file_editor`/删除类在受影响运行中即使 `none` 也进入审批
- [x] 6.5 在 `_approval_payload` 与 `_public_approval` 输出 `detail` 与 `influenced_by_untrusted`，验证聊天响应与审批查询接口字段一致
- [x] 6.6 在流式 `tool_status` 的 `end` 事件加入 `trust`/`source`，在 `tool_result` checkpoint 的 `state` 记录同样字段，验证 SSE 与历史步骤都能读取
- [x] 6.7 更新审批与事件测试，运行 `uv run pytest tests/test_agent_approvals_store.py tests/test_agent_framework_runtime.py tests/test_agent_streaming.py -q` 通过

## 7. Web Console 展示

- [x] 7.1 在 `ApprovalCard.vue` 增加受不可信内容影响警告、`detail` 展开/滚动区域，并保留无 `detail` 时的摘要回退
- [x] 7.2 在 `ApprovalCard` 组件测试中验证警告、完整命令、长内容滚动与凭据脱敏展示
- [x] 7.3 在 `ActionStep.vue` 增加 `trust` prop 与来源徽标，验证 `trusted` 不显示徽标、`untrusted/user_provided/user_context/derived` 显示对应标识
- [x] 7.4 在 `AgentChat.vue` 与 `checkpointSteps.js` 把 SSE/checkpoint 的 `trust`/`source` 传给步骤，验证实时与历史步骤一致
- [x] 7.5 验证旧事件、旧 checkpoint 与旧审批载荷缺少字段时不渲染徽标/警告且不报错
- [x] 7.6 运行 `cd web-console && npm test` 通过

## 8. 集成验证与文档

- [x] 8.1 新增端到端测试：知识库/网页/工作区文件含注入指令时，模型上下文中的内容均被封装，且后续高危工具强制审批
- [x] 8.2 新增端到端测试：文件引用/会话引用含闭合标签时不能逃逸，正常引用与引用编号不受影响
- [x] 8.3 在 `docs/agent-framework.md` 与 `docs/architecture.md` 记录可信边界、信任等级、审批底线与回滚开关
- [x] 8.4 运行全量后端测试 `uv run pytest -q` 通过
- [x] 8.5 运行前端构建 `cd web-console && npm run build` 通过
- [x] 8.6 手工冒烟：开启知识库与联网搜索，用含注入文本的文档/网页发消息，确认回复不执行注入、工具步骤显示来源、审批显示完整命令与影响警告

## Workflow follow-up

- 代码评审通过后归档本变更。
- 归档后确认主 specs 已包含新增能力与各 delta 的更新。
