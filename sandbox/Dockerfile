# Sandbox 镜像：既是 sandbox 编排服务（uvicorn sandbox.service:app），也是
# 每个工作区的 execution 容器（compose 服务的 image，工作区容器复用同一镜像 + sleep）。
#
# 构建上下文为仓库根（compose 里 build.context: ..），本目录下需有由
# uv.lock 导出的 requirements.txt（scripts/requirements.sh 一键导出，随依赖一起提交）：
#   以仓库根为上下文构建：docker build -t agent-hub-sandbox:local . -f sandbox/Dockerfile
#   deploy/ 下：docker compose build sandbox
FROM python:3.14-slim

# 执行容器以只读根运行，禁止写 .pyc；编排服务同样受益。
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# execution 容器需要的 shell/命令行工具 + 用固定 uid 1000 运行（与 agent-runtime
# 创建 workspace 目录的用户一致）。Dockerfile 不设 USER：编排服务需要读取
# /var/run/docker.sock；工作区容器的非 root 身份由运行时 --user 1000:1000 强制。
RUN apt-get update \
    && apt-get install -y --no-install-recommends bash coreutils grep findutils passwd \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 --shell /bin/bash sandbox

# 先只拷依赖清单，利用层缓存：requirements.txt 不变时安装不重跑
COPY sandbox/requirements.txt /tmp/requirements.txt
RUN pip install --require-hashes -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# 编排服务代码（uvicorn 从 /app 解析 sandbox 包）
COPY sandbox/__init__.py sandbox/service.py sandbox/docker_sandbox.py /app/sandbox/
COPY sandbox/runtime/ /app/sandbox/runtime/
# execution 容器内 helper 固定路径（只能由沙箱服务通过 docker exec 调用）
COPY sandbox/runtime/workspace_ops.py /opt/sandbox/workspace_ops.py
RUN chmod 0755 /opt/sandbox/workspace_ops.py \
    && mkdir -p /workspace

EXPOSE 8000

CMD ["uvicorn", "sandbox.service:app", "--host", "0.0.0.0", "--port", "8000"]
