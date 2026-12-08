# Design

## Context

- `GET /api/agents/<name>/chat/<sid>/usage` 返回 `prompt_tokens`、`completion_tokens`、`total_tokens`、`cost`、`latency_ms`、`llm_calls`、`runs`、`cache_hit_tokens`、`cache_miss_tokens`、`cache_write_tokens`、`cache_hit_rate`、`cost_basis` 与 `cache_reset_reasons`。
- `web-console` 的 `useConversation` 已管理上下文状态（`context` / `contextLoading` / `loadContext`），并在会话加载与 run 结束后刷新；`AgentChat.vue` 与 `ResumeView.vue` 都在顶部渲染 `ContextPanel`。
- `api/agent.js` 已导出 `getAgentUsage`，但当前没有调用方。
- 前端使用 Vue 3 + Vitest + `@vue/test-utils`；组件样式沿用现有 CSS 变量与紧凑面板风格。

## Goals / Non-Goals

**Goals:**

- 聊天与简历页都能看到会话级 token 消耗、成本与缓存使用率。
- 面板自动刷新、可手动刷新，加载/空/未上报/错误状态清晰。
- 缓存命中率与成本口径不误导：无数据时显示“未上报”，不伪造 0%。

**Non-Goals:**

- 不做每次运行的明细列表或趋势图；本次只展示会话聚合。
- 不新增后端接口、数据库字段或供应商能力配置。
- 不做跨会话对比、导出或告警。

## Decisions

### D1: 独立 `UsagePanel` 组件

在 `ContextPanel` 下方新增 `UsagePanel.vue`，保持两个面板职责分离。面板默认显示一行紧凑摘要，点击“详情”展开完整指标；不阻塞对话输入。替代方案是扩展 `ContextPanel`，但会把上下文压缩状态与用量统计耦合在一起，测试和复用都更差。

### D2: 状态放在 `useConversation`

新增 `usage`、`usageLoading`、`usageError` 与 `loadUsage`。`normalizeUsage` 对 snake_case 数值做防御性转换；`loadUsage` 使用 generation + sessionId 校验丢弃迟到响应。刷新点：`loadSession`、`refreshAfterRun`（发送与审批完成）、checkpoint 恢复、手动刷新；`clearSideState` 清空。自动刷新静默失败，手动刷新展示错误。

### D3: 展示与降级语义

- 紧凑摘要：输入 token、输出 token、成本、缓存命中率（仅当接口返回数值）。
- 明细：总 token、缓存命中/未命中/写入、成本口径、耗时、调用次数、运行数、重置原因。
- 命中率只在 `cache_hit_rate` 为有限数字时展示；否则显示“未上报”。不根据 0 值推断供应商能力。
- `cost_basis` 映射：`cache_aware` → “已按缓存价”；`upper_bound` → “未计缓存优惠（上限估算）”；未知值原样展示。
- `cache_reset_reasons` 映射为可读标签，计数为 0 或缺失时隐藏区块。
- 空数据（`runs=0`）显示“暂无用量”；接口失败显示“用量加载失败”，不改变聊天可用性。

### D4: 可访问性与视觉

- 命中率使用单条 `role="progressbar"` 的 meter，带 `aria-valuenow` / `aria-valuemin` / `aria-valuemax` 与文本百分比；文本与数值使用现有文本色，不使用颜色单独表达状态。
- 颜色沿用现有 CSS 变量与 `ContextPanel` 的紧凑面板风格；命中率使用品牌/成功色，不把低命中率标成错误（供应商可能不支持缓存）。
- 面板可折叠，默认只占一行；移动端允许摘要换行。

## Risks / Trade-offs

- [用量接口较慢] → 自动刷新静默执行且不阻塞对话；手动刷新才展示错误。
- [供应商不上报缓存] → 显示“未上报”，不显示 0%；避免用户误以为缓存完全失效。
- [响应字段形状变化] → `normalizeUsage` 做数值防御，缺失字段按 `null` 处理。
- [会话聚合无法定位单次运行] → 本次明确为会话级；后续如需明细再加 run-level 接口。
- [面板增加顶部占用] → 默认收起为一行摘要，详情按需展开。

## Migration Plan

- 纯前端变更，随 `web-console` 一起发布；无数据迁移。
- 回滚只需回退前端版本；后端 `/usage` 字段保持兼容。
