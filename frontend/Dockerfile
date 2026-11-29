# agent-hub 前端镜像：多阶段构建
#   阶段 1（builder）：node 环境里 npm ci + vite build，产出静态文件 dist/
#   阶段 2（runtime）：nginx 托管静态产物，并作为整套应用的唯一入口反向代理 API
# 构建上下文为 frontend/ 目录：
#   cd frontend && docker build -t agent-hub-web:dev .
FROM node:24-alpine AS builder

# 受限网络环境（如企业代理）可通过 --build-arg NODE_USE_ENV_PROXY=1 让
# Node/npm 使用 HTTP(S)_PROXY；普通构建保持默认 0。
ARG NODE_USE_ENV_PROXY=0
ENV NODE_USE_ENV_PROXY=$NODE_USE_ENV_PROXY

# 受限网络若使用自签名代理 CA，可传入 base64 证书；普通构建留空即可。
ARG PROXY_CA_CERT_B64
RUN if [ -n "$PROXY_CA_CERT_B64" ]; then \
      echo "$PROXY_CA_CERT_B64" | base64 -d > /tmp/proxy-ca.crt; \
    fi
ENV NODE_EXTRA_CA_CERTS=/tmp/proxy-ca.crt

WORKDIR /build

# 先只拷贝依赖清单，利用层缓存：package-lock.json 不变时 npm ci 不重跑
COPY package.json package-lock.json ./
# 受限网络可指定 NPM_REGISTRY（如 https://registry.npmjs.org/）覆盖 lockfile
# 中的镜像源地址；普通构建留空，直接使用 lockfile 的 resolved 地址。
ARG NPM_REGISTRY=
RUN if [ -n "$NPM_REGISTRY" ]; then \
      sed -i "s#https://registry.npmmirror.com#${NPM_REGISTRY%/}#g" package-lock.json; \
    fi \
    && npm ci

# 再拷贝其余源码并构建（.dockerignore 已排除 node_modules/ dist/）
COPY . .
RUN npm run build

FROM nginx:1.27-alpine

# nginx 官方镜像会在启动时用 envsubst 渲染 /etc/nginx/templates/*.template
# （只替换 ${VAR} 形式的引用）到 /etc/nginx/conf.d/，
# UPSTREAM_SERVER / UPSTREAM_AGENT 由此注入（compose 里定义，见 deploy/.env.example）。
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template

# 启动前检查：两个上游变量未设置时给出中文提示并拒绝启动
COPY nginx/10-check-upstream-env.sh /docker-entrypoint.d/10-check-upstream-env.sh
RUN chmod +x /docker-entrypoint.d/10-check-upstream-env.sh

# 静态产物
COPY --from=builder /build/dist /usr/share/nginx/html

EXPOSE 80
