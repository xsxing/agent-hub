# Design

## Context

上一轮的 `prompt_security` 已提供 `TrustLevel`、`context_influenced`、`ToolSpec.result_trust`、审批详情与高危工具审批底线。本变更在其上增加“工具 sink 策略”，把标记升级为执行前的确定性 allow/require_approval/block。现有审批状态机、事件、checkpoint 与前端审批卡片可直接复用，无需数据库迁移。

## Goals / Non-Goals

**Goals:**

- 在工具执行前统一评估 sink 策略，返回决策、风险等级与原因。
- 覆盖终端外传、`read_url`/`web_search` 出口、MCP 写工具与受影响运行。
- 审批载荷与前端展示风险信息；红队用例进 CI。
- 确定性、零新依赖、默认开启、可回滚。

**Non-Goals:**

- 不做逐 token 污点追踪（当前模型 API 无法提供 token 级来源）。
- 不做 DNS 解析后的私网检测与 DNS rebinding 防护；本次只检查 URL 字面量与主机名规则。
- 不引入注入分类器、dual LLM 或新外部服务。
- 不改变工具业务语义与 MCP/Tool Bridge 协议。

## Decisions

### D1：新增 `agent-runtime/agent_runtime/sink_policy/` 模块

- `models.py`：`SinkDecision`（`allow`/`require_approval`/`block`）、`RiskLevel`（`low`/`medium`/`high`）、`SinkEvaluation(decision, risk_level, reason, rule)`。
- `rules.py`：内置规则函数，按工具名分派。
- `engine.py`：`evaluate_sink(tool, arguments, *, context_influenced, trust, settings)`，按 `block > require_approval > allow` 合并结果。

集中模块便于测试与新增规则；替代方案是把判断散落在各 ToolSource，缺点是难以保证一致性与可观测性。

### D2：规则优先级与风险映射

- `block` 优先：管道下载执行、私网/元数据 URL、deny 域名、明显外传命令。
- `require_approval` 次之：受影响运行的写工具、可疑 `curl`/`wget`/`nc`/`ssh`/`scp`、敏感路径读取、夹带 URL/长 token 的搜索查询。
- `allow` 兜底：只读且无风险规则命中。
- 风险默认 `low`；受影响写工具/可疑命令/搜索查询为 `medium`；外传、私网、管道执行、敏感路径为 `high`。

### D3：出口治理

`read_url` 只允许 http/https、无用户名密码；阻断：

- 回环/私网/链路本地字面量：`127.0.0.0/8`、`10/8`、`172.16/12`、`192.168/16`、`169.254/16`、`::1`、`fc00::/7`、`fe80::/10`；
- `localhost`、`*.local`、`metadata.google.internal`、`169.254.169.254`；
- 配置的 deny 域名；配置 allow 列表时只允许列表内域名。

`web_search` 在 `context_influenced=true` 时，若 query 含 URL 或连续 64+ 字符的 base64/hex token，返回 `require_approval`（medium/high）。

### D4：运行时集成

在 `framework/agent.py` 的 `execute_tools` 中，先计算 `context_influenced`，再调用 `evaluate_sink`：

- `block`：构造 `Observation(ok=False, text="已阻断：<reason>")`，不执行工具，写入 tool result 事件。
- `require_approval`：置 `needs_approval=True`，把 `risk_level`、`risk_reason`、`sink_decision` 放入 `interrupt` payload。
- `allow`：按现有 `ApprovalPolicy` 与高危底线继续。

审批记录继续写 `agent_approvals.arguments` JSONB：`{"summary", "detail", "influenced_by_untrusted", "risk_level", "risk_reason", "sink_decision"}`；`_approval_payload`/`_public_approval` 透出这些字段。

### D5：配置

- `AGENT_SINK_POLICY_ENABLED`（默认 `true`）：总开关。
- `AGENT_SINK_POLICY_ALLOWED_DOMAINS`：逗号分隔；为空表示不限制。
- `AGENT_SINK_POLICY_DENIED_DOMAINS`：逗号分隔；优先于 allow。
- `AGENT_SINK_POLICY_SEARCH_MAX_QUERY_CHARS`（默认 `2048`）：搜索查询长度上限。

### D6：前端

`ApprovalCard.vue` 增加风险徽标（低/中/高）与 `risk_reason`；旧审批缺少字段时按默认风险展示。保留现有“外部内容影响警告”和完整操作内容。

### D7：红队与可观测性

新增固定测试夹具：恶意文档/网页/工作区文件/会话引用 + 工具参数样本。断言：

- 不审批不执行高危工具；
- 私网/元数据 URL 被阻断；
- 管道下载执行被阻断；
- 受影响写工具进入审批；
- 封装不逃逸、外传查询被升级。

策略命中记录 `tool`、`decision`、`risk_level`、`rule`，不记录凭据或完整敏感内容。

## Risks / Trade-offs

- [误报导致正常命令被阻断] → 只阻断明显模式（管道下载执行、私网/元数据 URL）；可疑但非明显的外传只升级审批。
- [DNS rebinding / 解析后私网] → 本次只查字面量与主机名；文档标注限制，后续可在出口代理做 DNS/IP 校验。
- [允许域名仍可外传] → allow 列表是显式信任；配合审批与数据流策略使用。
- [策略范围扩大导致审批变多] → 受影响运行才升级；提供总开关回滚。
- [与上一轮高危审批底线重叠] → 统一由 `evaluate_sink` 给原因，避免两套逻辑各自解释。

## Migration Plan

1. 先合入 sink_policy 模块与单元/红队测试，默认开关开启。
2. 接入运行时与审批载荷，更新前端。
3. 部署 agent-runtime 与 web-console；无数据库迁移。
4. 回滚：`AGENT_SINK_POLICY_ENABLED=false` 并重启 agent-runtime。
5. 观察：审批率、阻断率、规则命中分布与误报。

## Open Questions

- 是否在后续版本把出口治理下沉到代理层做 DNS/IP 校验？本次不改变网络架构，留待评估。
