# Automation JWT Refresh Implementation Plan

> Steps use checkbox tracking; execute natively task-by-task with TDD.

**Goal:** 后台定时任务/Webhook/批次在 access JWT 过期时用各自独立 refresh token 自动刷新并继续执行。
**Architecture:** Hub Server 新增独立签发 refresh token 的端点；Agent Runtime 为三类资源加密保存 refresh token；调度 worker 遇 401 锁行刷新并写回新密文。
**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, httpx, Fernet, pytest。
**Spec:** `docs/superpowers/specs/2026-12-22-automation-token-refresh-design.md`

## Global Constraints
- 不改调用方创建/更新 API 的请求体结构。
- 旧资源（无 encrypted_refresh_token）行为不变：过期仍记 `token_expired`。
- 迁移接在 `a4b5c6d7e8f9` 之后；`downgrade` 可逆。
- 不记录明文令牌/refresh token 日志。

## Review Focus
- 登录浏览器 refresh token 与后台独立 refresh token 互不消费：刷新后台 token 后，浏览器原 refresh token 仍可用。
- 多 worker 并发刷新同一资源时行锁串行化，不出现两个 worker 消费同一个一次性 refresh token。
- 创建任务时 Hub 返回 401/网络错误需明确映射 401/502 且不落半条记录。
- 刷新成功后新 access+refresh 密文必须写回对应资源行，下一次运行继续可用。
- 模拟 access 过期但 refresh 有效应自动恢复；refresh 也失效才 token_expired。
