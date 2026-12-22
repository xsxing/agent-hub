# Design

## Context

知识库入库完成后由 `knowledge/ingestion.py` 在 worker 中把文档置为 `ready` 并写入 `KbChunk`；`knowledge/retrieval.py` 已能返回包含 `filename`、`heading_path` 与片段的候选结果。当前没有通知基础设施或问题关注表。

## Goals / Non-Goals

**Goals:**
- 新增问题关注实体、生命周期 API 与入库后判定流程。
- 在原会话内以轻量标记与依据卡片呈现提醒，不依赖新的全局通知系统。

**Non-Goals:**
- 不实现全局站内信/未读红点收件箱。
- 不自动重跑会话或消耗模型额度重新回答，重新回答由用户显式触发。
- 不修改知识库检索排序或分块算法。

## Decisions

- **数据模型**：新增 `kb_answer_watch`（`id`、`user_id`、`kb_id`、`session_id`、`message_id`、`question`、`status`、`checked_document_ids` JSONB、`evidence` JSONB、时间戳）。证据含 `document_id`、`chunk_id`、`filename`、`heading_path`、`content`/`quote`。唯一约束按用户维度限制重复关注；取消即更新状态。
- **触发位置**：在 `process_document` 成功置 `ready` 并提交 chunk 后触发 `check_watches_for_document`（异步任务/同一 worker 内执行，失败记录日志不影响入库状态）。只查询该 `kb_id` 下 `pending` 关注，并把 `document_id` 加入 `checked_document_ids` 保证重复处理幂等。
- **候选与判定**：按该文档的 chunk 做检索候选（复用 `knowledge/retrieval` 的混合召回逻辑，限制 `document_id=doc.id`，取 top-k），没有任何候选直接结束；有候选时调用 LLM gateway，使用严格判定提示词，要求返回是否明确回答以及引用片段；只有明确回答才写入 evidence 并将状态置为 `notified`。未命中保持 `pending`。
- **提醒读取**：消息历史/会话接口附带该消息的关注状态与 evidence，或提供按会话查询关注接口；前端在原回答旁渲染关注按钮/标记与依据卡片。无需新增全局通知表。
- **重新回答**：前端点击后以关注问题调用既有发送流程，保留原会话历史；来源依据通过消息引用/文本带到新轮次。

## Risks / Trade-offs

- 误报（相关但未回答问题）→ 严格提示词要求必须能从原文得出答案；测试覆盖无数量文档不触发。
- 每个新文档对多个关注都调用 LLM 成本 → 先检索过滤候选，仅对命中候选的关注调用判定，并限制候选 top-k。
- 入库 worker 阻塞或失败 → 判定在 `ready` 提交后执行并捕获异常，不改变文档状态；去重记录保证重试不重复提醒。
- 用户编辑原问题后语义偏移 → 保存用户最终确认的完整问题文本。
