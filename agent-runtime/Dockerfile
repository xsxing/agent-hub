# Agent Runtime（agent-runtime）镜像：AI agent 服务（FastAPI + uvicorn + DeepSeek）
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

# 数据库迁移自检在应用 lifespan 中完成，失败即拒绝启动。
# agent 主路径的一次回复（尤其工具调用循环）可能几十秒；uvicorn 默认不限制
# 请求处理时长，nginx 的 proxy_read_timeout 300s 与之对齐即可。
CMD ["uvicorn", "agent_runtime.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--access-log"]
