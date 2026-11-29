# Tool Bridge（tool-bridge）镜像：调用 MCP 的一方（Flask REST 服务）
# 构建上下文为仓库根（compose 里 build.context: ..），本目录下需有由
# uv.lock 导出的 requirements.txt（scripts/requirements.sh 一键导出，随依赖一起提交）：
#   以仓库根为上下文构建：docker build -t agent-hub-tool-bridge:dev . -f tool-bridge/Dockerfile
#   deploy/ 下：docker compose build tool-bridge
FROM python:3.14-slim

# 独立虚拟环境（不在镜像里装 uv，直接 pip 安装带哈希锁定的依赖）
ENV VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 先只拷依赖清单，利用层缓存：requirements.txt 不变时安装不重跑
COPY tool-bridge/requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
    && pip install --require-hashes -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# 再拷入子项目代码（WORKDIR /app → 容器内布局 /app/tool_bridge/）
COPY tool-bridge/tool_bridge/ /app/tool_bridge/

# 非 root 运行
RUN useradd --create-home --uid 1000 demo \
    && chown -R demo:demo /app
USER demo

EXPOSE 8000

# --timeout 120 与 nginx 的 proxy_read_timeout 120s 对齐：MCP 调用链路慢时
# 默认 30s 就会被 master 杀掉、客户端拿到 502
CMD ["gunicorn", "--workers", "2", "--timeout", "120", "--bind", "0.0.0.0:8000", "--access-logfile", "-", "tool_bridge.wsgi:app"]
