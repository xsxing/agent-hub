# Hub Server（hub-server）镜像：MCP 服务端 + 用户系统
# 构建上下文为仓库根（compose 里 build.context: ..），本目录下需有由
# uv.lock 导出的 requirements.txt（scripts/requirements.sh 一键导出，随依赖一起提交）：
#   以仓库根为上下文构建：docker build -t agent-hub-hub-server:dev . -f hub-server/Dockerfile
#   deploy/ 下：docker compose build hub-server
FROM python:3.14-slim

# 独立虚拟环境（不在镜像里装 uv，直接 pip 安装带哈希锁定的依赖）
ENV VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 先只拷依赖清单，利用层缓存：requirements.txt 不变时安装不重跑
COPY hub-server/requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
    && pip install --require-hashes -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# 再拷入子项目代码（WORKDIR /app → 容器内布局 /app/hub_server/）
COPY hub-server/hub_server/ /app/hub_server/

# 非 root 运行
RUN useradd --create-home --uid 1000 demo \
    && chown -R demo:demo /app
USER demo

EXPOSE 8000

# JWT_SECRET 未设置时拒绝启动，给中文提示（不能靠 compose 的 ${VAR:?}，
# 否则 docker compose up -d db 也会被拦）。sh -c 的脚本检查完变量后
# exec "$@" 交给 CMD（uvicorn）运行。
ENTRYPOINT ["/bin/sh", "-c", "if [ -z \"$JWT_SECRET\" ]; then echo '错误：环境变量 JWT_SECRET 未设置，拒绝启动。请在 deploy/.env 里填写 JWT_SECRET（生成方式：python -c \"import secrets; print(secrets.token_hex(32))\"）后重新 docker compose up。' >&2; exit 1; fi; exec \"$@\"", "--"]
# 同一个 FastAPI/ASGI 进程提供 /mcp、/sse、/messages/ 与 /api、/health、/docs；
# SSE 长连接由 uvicorn 保持，网关侧关闭缓冲并放长读超时。
CMD ["uvicorn", "hub_server.asgi:app", "--host", "0.0.0.0", "--port", "8000"]
