# Agent Runtime（agent-runtime）镜像：AI agent 服务（Flask + DeepSeek）
# 构建上下文为仓库根（compose 里 build.context: ..），本目录下需有由
# uv.lock 导出的 requirements.txt（scripts/requirements.sh 一键导出，随依赖一起提交）：
#   以仓库根为上下文构建：docker build -t agent-hub-agent-runtime:dev . -f agent-runtime/Dockerfile
#   deploy/ 下：docker compose build agent-runtime
FROM python:3.14-slim

# 独立虚拟环境（不在镜像里装 uv，直接 pip 安装带哈希锁定的依赖）
ENV VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 先只拷依赖清单，利用层缓存：requirements.txt 不变时安装不重跑
COPY agent-runtime/requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
    && pip install --require-hashes -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# 再拷入子项目代码（WORKDIR /app → 容器内布局 /app/agent_runtime/）
COPY agent-runtime/agent_runtime/ /app/agent_runtime/

# 非 root 运行；/data/workspaces 是 compose 命名卷的挂载点，
# 目录必须在镜像里创建并 chown 给 demo，否则挂载空卷后 demo 无法写入。
RUN useradd --create-home --uid 1000 demo \
    && mkdir -p /data/workspaces \
    && chown -R demo:demo /app /data
USER demo

EXPOSE 8000

# DEEPSEEK_API_KEY 由应用自身在启动时校验（无 Key fail fast），这里直接透传即可
# --timeout 300 与 nginx 的 proxy_read_timeout 300s 对齐：agent 主路径同步调
# DeepSeek，一次回复（尤其工具调用循环）可能几十秒，默认 30s 会被 master 杀掉、客户端拿到 502
CMD ["gunicorn", "--workers", "2", "--threads", "4", "--worker-tmp-dir", "/dev/shm", "--timeout", "300", "--bind", "0.0.0.0:8000", "--access-logfile", "-", "agent_runtime.wsgi:app"]
