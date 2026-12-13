# Tasks

## 1. Sink Policy 基础

- [x] 1.1 新建 `agent-runtime/agent_runtime/sink_policy/`（`models.py`、`rules.py`、`engine.py`、`__init__.py`），验证导入与包结构
- [x] 1.2 实现 `SinkDecision`、`RiskLevel`、`SinkEvaluation` 与 `evaluate_sink`，验证决策优先级与默认风险
- [x] 1.3 在 `framework/config.py` 增加 `sink_policy_enabled`、allow/deny 域名、搜索查询上限及环境变量解析，验证默认值与非法值
- [x] 1.4 新增 `tests/test_sink_policy.py` 覆盖私网/元数据 URL、deny/allow 域名、管道执行、可疑外传、搜索查询与受影响写工具，运行通过

## 2. 运行时与审批集成

- [x] 2.1 在 `framework/agent.py` 的 `execute_tools` 中调用 `evaluate_sink`，验证 `block` 不执行、`require_approval` 中断、`allow` 保持原行为
- [x] 2.2 把 `risk_level`、`risk_reason`、`sink_decision` 放入 `interrupt` 与 `AgentInterrupted`，验证图暂停后应用层可读取
- [x] 2.3 把风险字段写入 `agent_approvals.arguments` JSONB，并在 `_approval_payload`/`_public_approval` 透出，验证聊天与查询接口一致
- [x] 2.4 更新运行时与审批测试，运行 `uv run pytest tests/test_agent_framework_runtime.py tests/test_agent_approvals_store.py tests/test_agent_framework_api.py tests/test_agent_streaming.py -q` 通过

## 3. 规则与红队

- [x] 3.1 实现终端 sink 规则：管道下载执行阻断、可疑 curl/wget/nc/ssh/scp 升级审批、敏感路径读取升级
- [x] 3.2 实现 `read_url`/`web_search` 出口治理：私网/回环/链路本地/元数据/deny/allow 与夹带 URL/长 token 查询
- [x] 3.3 实现受影响写工具强制审批（含 MCP 写工具），验证 agent 策略为 `none` 时仍进入审批
- [x] 3.4 新增红队集成用例：恶意文档/网页/工作区文件/会话引用 + 工具参数，断言不审批不执行高危工具、外传被阻断、封装不逃逸
- [x] 3.5 运行红队与相关测试，运行 `uv run pytest tests/test_sink_policy.py tests/test_agent_framework_api.py -q` 通过

## 4. 前端风险展示

- [x] 4.1 `ApprovalCard.vue` 增加风险等级徽标与 `risk_reason`，保留外部影响警告与完整操作内容
- [x] 4.2 增加组件测试覆盖低/中/高风险、旧审批缺字段兼容与长内容展示
- [x] 4.3 运行 `cd web-console && npm test` 通过

## 5. 文档与整体验证

- [x] 5.1 在 `docs/agent-framework.md` 与 `docs/operations.md` 记录 sink 策略、出口治理、风险字段与回滚开关
- [x] 5.2 运行全量后端测试 `uv run pytest -q` 通过
- [x] 5.3 运行前端构建 `cd web-console && npm run build` 通过
- [x] 5.4 实机/接口冒烟：受影响运行中 `read_url` 私网被阻断、`terminal curl` 升级审批、审批卡片显示风险等级与原因

## Workflow follow-up

- 代码评审通过后归档本变更。
- 归档后确认主 specs 已包含 `agent-sink-policy` 与两个 delta 的更新。
