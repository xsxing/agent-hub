# Design

## Context

- `deepseek.py` 的 `except (openai.APIConnectionError, httpx2.HTTPError, OSError)` 捕获的是 openai SDK 的底层 HTTP 异常；`httpx2` 当前由 openai 传递引入（uv.lock 锁定 2.16.2），但模块级 `import httpx2` 使它成为事实上的直接依赖。
- agent 镜像 CMD 为 2 个同步 gunicorn worker（`--timeout 120`）；healthcheck 在 compose 里是 10s 间隔 / 3s 超时 / 6 次重试。

## Goals / Non-Goals

**Goals:**
- agent 的直接依赖与实际 import 一致，openai 升级不再隐形破坏启动。
- LLM 长请求不占满 worker：`/health` 与第三并发请求在两个慢请求进行中仍即时响应。
- 不改变任何 API 行为；部署形态（镜像、compose 服务、端口）不变。

**Non-Goals:**
- 不引入异步框架 / aiohttp / FastAPI（改动面不成比例）。
- 不调整 migrate-* 一次性服务与另两个后端镜像（它们没有长请求问题）。

## Decisions

- **显式声明 `httpx2==2.16.2`**：与 uv.lock 当前解析一致，等于把传递依赖钉成直接依赖；openai 升级时 `uv lock` 会暴露冲突而不是运行时才崩。备选"删掉 httpx2 的 except 分支只留 OSError"被否——`httpx2.HTTPError` 的语义分类（network）是有价值的。
- **gthread 而非加 worker 数**：`--workers 2 --threads 4`（8 个并发槽）。同步 worker 加线程对 I/O 等待型负载（LLM 调用）有效，内存增长远小于 8 个进程；不换 gevent/eventlet（引入 monkey-patch 复杂度）。`--timeout 120` 含义不变（任务整体时长上限，线程数不影响）。
- **healthcheck timeout 3s → 5s**：gthread 后 `/health` 本应即时；留余量避免偶发抖动误报，且 5s 仍远小于 interval 10s。

## Risks / Trade-offs

- gthread 下线程共享 SQLAlchemy 引擎连接池——每请求一个 Session（Flask-SQLAlchemy 作用域会话），池默认大小 5 + overflow 10，8 个并发槽峰值可能触顶排队；演示负载可接受，报告里记录。
- `httpx2` 显式声明后，若未来 openai 换回 httpx（1.x 生态），锁文件升级会直接报冲突——这正是期望的"早失败"。
