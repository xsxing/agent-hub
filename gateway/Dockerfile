# agent-hub gateway 镜像：多阶段构建
#   阶段 1（builder）：Node 构建 web-console/ 静态产物 dist/
#   阶段 2（runtime）：nginx 托管静态资源，并作为整套应用的唯一 API 入口
# 构建上下文为仓库根：
#   docker build -f gateway/Dockerfile -t agent-hub-gateway:dev .
FROM node:24-alpine AS builder

ARG NODE_USE_ENV_PROXY=0
ENV NODE_USE_ENV_PROXY=$NODE_USE_ENV_PROXY

ARG PROXY_CA_CERT_B64
RUN if [ -n "$PROXY_CA_CERT_B64" ]; then \
      echo "$PROXY_CA_CERT_B64" | base64 -d > /tmp/proxy-ca.crt; \
    fi
ENV NODE_EXTRA_CA_CERTS=/tmp/proxy-ca.crt

WORKDIR /build

# 只拷贝依赖清单，package-lock.json 不变时 npm ci 层缓存可复用
COPY web-console/package.json web-console/package-lock.json ./

ARG NPM_REGISTRY=
RUN if [ -n "$NPM_REGISTRY" ]; then \
      sed -i "s#https://registry.npmmirror.com#${NPM_REGISTRY%/}#g" package-lock.json; \
      sed -i "s#https://cdn.npmmirror.com/packages#${NPM_REGISTRY%/}#g" package-lock.json; \
    fi \
    && npm ci

# 拷贝前端源码并构建（根 .dockerignore 已排除 node_modules/dist 等）
COPY web-console/ ./
RUN npm run build

FROM nginx:1.27-alpine

# nginx 官方镜像启动时用 envsubst 渲染 templates/*.template 到 conf.d/
# UPSTREAM_HUB_SERVER / UPSTREAM_AGENT_RUNTIME 由 compose 注入
COPY gateway/nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY gateway/nginx/10-check-upstream-env.sh /docker-entrypoint.d/10-check-upstream-env.sh
RUN chmod +x /docker-entrypoint.d/10-check-upstream-env.sh

COPY --from=builder /build/dist /usr/share/nginx/html

EXPOSE 80
