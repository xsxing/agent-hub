# Proposal

## Why

两处运行时隐患（均来自最终整体审查的 deferred minors）：① `agent-runtime/agent_runtime/deepseek.py` 直接 `import httpx2`——这是 openai 的传递依赖，模块级导入意味着 openai 升级换掉 HTTP 层时 agent 启动即崩，而它未在 `agent-runtime/pyproject.toml` 声明；② agent 镜像只跑 2 个同步 gunicorn worker，LLM 回复动辄几十秒——两个并发请求就把 worker 占满，`/health` 排队后 healthcheck（3s 超时）可能误报 unhealthy，第三个请求只能排队。

## What Changes

- `agent-runtime/pyproject.toml`：显式声明 `httpx2==2.16.2`（与 uv.lock 解析一致）；`bash scripts/requirements.sh` 重新导出三份 requirements.txt（agent 侧内容不变，仍是锁文件导出）。
- `agent-runtime/Dockerfile`：gunicorn 从 2 个同步 worker 改为 `--workers 2 --threads 4`（gthread：worker 线程池，LLM 等待 I/O 时让出，`/health` 与第三个并发请求不再排队）；`--timeout 120` 保留。
- `deploy/docker-compose.yml`：agent healthcheck 超时 3s → 5s（gthread 后已宽裕，留余量）。
- 验证：并发场景实测——两个并发慢请求进行中，`/health` 仍即时 200；全量测试与镜像构建不回归。

## Capabilities

### New Capabilities
（无——两项都是部署/依赖加固，不改变任何外部可观察行为，不新增需求。）

### Modified Capabilities
（无既有 spec 涉及。）
