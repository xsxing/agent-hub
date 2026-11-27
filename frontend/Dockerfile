# mcp-demo 前端镜像：多阶段构建
#   阶段 1（builder）：node 环境里 npm ci + vite build，产出静态文件 dist/
#   阶段 2（runtime）：nginx 托管静态产物，并作为整套应用的唯一入口反向代理 API
# 构建上下文为 frontend/ 目录：
#   cd frontend && docker build -t mcp-demo-web:dev .
FROM node:22-alpine AS builder

WORKDIR /build

# 先只拷贝依赖清单，利用层缓存：package-lock.json 不变时 npm ci 不重跑
COPY package.json package-lock.json ./
RUN npm ci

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
