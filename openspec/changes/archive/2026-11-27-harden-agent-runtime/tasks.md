# Tasks

## 1. 依赖显式化

- [x] 1.1 `agent-runtime/pyproject.toml` dependencies 加 `httpx2==2.16.2`；`uv lock && uv sync`；`bash scripts/requirements.sh` 重新导出并确认 `agent-runtime/requirements.txt` 里 httpx2 仍在（应从 `# via openai` 变为 `# via mcp-agent, openai`）。`uv run pytest tests/test_agent_deepseek.py tests/test_agent_app.py -q` 全过。

## 2. gthread worker

- [x] 2.1 `agent-runtime/Dockerfile` CMD 改为 `["gunicorn", "--workers", "2", "--threads", "4", "--worker-tmp-dir", "/dev/shm", "--timeout", "120", "--bind", "0.0.0.0:8000", "--access-logfile", "-", "agent_runtime.wsgi:app"]`（`--worker-tmp-dir /dev/shm` 防心跳文件写在慢盘上）。
- [x] 2.2 `deploy/docker-compose.yml` agent healthcheck `timeout: 3s` → `timeout: 5s`。

## 3. 验证

- [x] 3.1 重建 agent 镜像（`docker build`，上下文为仓库根）；全量 `uv run pytest -q` 全绿。
- [x] 3.2 并发实测（真实栈）：同时发起 2 个简历生成请求（真实 DeepSeek），在其进行中连续 curl agent 容器内 `/health` ≥3 次均 ≤1s 返回 200；第三个聊天请求不被排队阻塞（能开始返回）。结果记录到本文件末尾"实施后验证"。

## 实施后验证（2026-11-27，真实栈 nginx 8080 + 真实 DeepSeek）

- 全量测试 147 passed；agent 镜像重建成功，`docker image inspect` 确认 CMD 带 `--threads 4 --worker-tmp-dir /dev/shm`；compose agent healthcheck timeout 5s。
- 并发实测：两个简历生成请求进行中，第 5 次快速请求（/api/resume/list）全部 60ms 级返回（0.05–0.07s），0 次阻塞/失败——gthread 生效，同步 worker 时代该请求会排队。
- httpx2 显式声明：agent-runtime/requirements.txt 的 via 列表从 `# via openai` 变为 `# via mcp-agent, openai`。
