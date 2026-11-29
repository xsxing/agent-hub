#!/bin/sh
# agent-hub gateway 容器启动前检查：
# UPSTREAM_HUB_SERVER / UPSTREAM_AGENT_RUNTIME 未设置时给出中文提示并拒绝启动，
# 避免带着空上游把 nginx 拉起来（所有 API 都会失败）。
# 本脚本放在 /docker-entrypoint.d/ 下，由 nginx 官方镜像的入口脚本在启动前执行。

set -e

MISSING=""

if [ -z "${UPSTREAM_HUB_SERVER}" ]; then
    MISSING="${MISSING} UPSTREAM_HUB_SERVER"
fi

if [ -z "${UPSTREAM_AGENT_RUNTIME}" ]; then
    MISSING="${MISSING} UPSTREAM_AGENT_RUNTIME"
fi

if [ -n "${MISSING}" ]; then
    echo "错误：缺少必需的环境变量：${MISSING}" >&2
    echo "nginx 需要它们来反向代理后端 API（nginx 是整套应用的唯一入口）：" >&2
    echo "  UPSTREAM_HUB_SERVER — Hub Server 认证服务地址，例如 http://hub-server:8000（/api/auth 转发到这里）" >&2
    echo "  UPSTREAM_AGENT_RUNTIME  — Agent Runtime 服务地址，例如 http://agent-runtime:8000（其余 /api 转发到这里）" >&2
    echo "请在 docker-compose.yml（deploy/）或 docker run -e 中设置后重试。" >&2
    exit 1
fi

echo "检查通过：UPSTREAM_HUB_SERVER=${UPSTREAM_HUB_SERVER}，UPSTREAM_AGENT_RUNTIME=${UPSTREAM_AGENT_RUNTIME}"
