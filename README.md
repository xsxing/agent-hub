# mcp-demo：Flask MCP 服务端 + 调用方

两个独立的 Flask 项目，项目二通过 MCP 协议调用项目一。

| 目录 | 角色 | 默认端口 |
|---|---|---|
| `mcp_server/` | 项目一：MCP 服务端 + 用户系统，在 `/mcp` 上提供订单类工具 | 8001 |
| `mcp_client/` | 项目二：调用方，调用项目一的工具，对外提供 REST 接口和命令行 | 8002 |

```
前端 / 脚本 ──带用户的 access token──▶ 项目二 ──MCP（Streamable HTTP）──▶ 项目一 /mcp
                                      （Flask）                          验令牌 → 识别用户 → 执行工具
```

## 认证方案

采用 **JWT Bearer 令牌**。MCP 官方授权规范把 MCP 服务端定义为"校验 Bearer 令牌的 OAuth 资源服务器"，
本项目的 `/mcp` 就是按这个角色实现的；用户系统采用业界通用的做法：

- **密码**：bcrypt 哈希后入库，不保存明文。
- **access token**：JWT（HS256），30 分钟过期。服务端不存状态，直接验签并检查过期，然后回库确认用户还在。
- **refresh token**：随机串，库里只存 SHA-256 哈希，14 天过期；每用一次就换新的，登出即撤销。
- **身份传递**：请求方带上 `Authorization: Bearer <access_token>`，项目二原样转发给项目一，
  项目一验签后识别出用户。订单工具按这个身份做数据隔离。

没有实现的部分：完整的 OAuth 授权服务器（授权码 + PKCE 登录跳转、`.well-known` 元数据发现、动态客户端注册）。
那是第三方 MCP 客户端让用户登录后接入时才需要的；到时接 Keycloak、Auth0、Authing 这类产品，
`/mcp` 改成校验它们签发的令牌即可（HS256 相应换成 RS256 / EdDSA + JWKS）。

## 快速开始

需要 Python 3.10+。以下命令都在本目录执行。

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt                    # 只跑其中一个项目时装它自己的 requirements.txt

export JWT_SECRET=$(python -c "import secrets; print(secrets.token_hex(32))")
```

```bash
# 终端 1：项目一
gunicorn -w 4 -b 0.0.0.0:8001 mcp_server.wsgi:app

# 终端 2：项目二
gunicorn -w 4 -b 0.0.0.0:8002 mcp_client.wsgi:app

# 没有 gunicorn（Windows）时用 Flask 自带服务器：
python -m flask --app mcp_server.wsgi run --port 8001
python -m flask --app mcp_client.wsgi run --port 8002
```

SQLite 数据库默认建在 `instance/mcp_demo.db`，首次启动自动建表。

## 使用方式

### 1. 注册并登录（项目一）

第一个注册的用户是管理员，之后都是普通用户。

```bash
curl -X POST localhost:8001/api/auth/register -H 'Content-Type: application/json' \
     -d '{"username": "alice", "password": "password123"}'
curl -X POST localhost:8001/api/auth/login -H 'Content-Type: application/json' \
     -d '{"username": "alice", "password": "password123"}'
# {"access_token": "eyJ...", "token_type": "Bearer", "expires_in": 1800, "refresh_token": "...", "user": {...}}
```

### 2. 命令行（项目二）

```bash
python -m mcp_client.call register alice          # 注册
python -m mcp_client.call login alice             # 登录，令牌存在 ~/.mcp_demo_credentials.json
python -m mcp_client.call tools                   # 列出工具
python -m mcp_client.call call create_order amount=99.5 status=paid
python -m mcp_client.call call query_order order_id=1
python -m mcp_client.call call list_orders --json '{"status": "paid"}'
python -m mcp_client.call logout
```

access token 过期后会自动用 refresh token 续期。`--server` 指定项目一的 MCP 地址。

### 3. REST 接口（项目二）

请求方必须带用户的 access token：

```bash
TOKEN=<上一步拿到的 access_token>
curl localhost:8002/api/tools -H "Authorization: Bearer $TOKEN"
curl -X POST localhost:8002/api/tools/create_order/call -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' -d '{"amount": 99.5}'
```

### 4. 直接调 MCP（任何 MCP 客户端）

MCP 地址是 `http://<主机>:8001/mcp`，传输层为 Streamable HTTP，请求头带 `Authorization: Bearer <access_token>`。
用代码调时可以直接复用项目二里的 `mcp_client.client.McpClient`。

## 接口清单

项目一：

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/register` | 注册，`{username, password}` |
| POST | `/api/auth/login` | 登录，返回 access token 和 refresh token |
| POST | `/api/auth/refresh` | 用 refresh token 换一对新令牌，旧的作废 |
| POST | `/api/auth/logout` | 撤销 refresh token |
| GET | `/api/auth/me` | 当前用户信息 |
| POST | `/mcp` | MCP 端点（JSON-RPC） |
| GET | `/health` | 健康检查 |

MCP 工具：

| 工具 | 参数 | 说明 |
|---|---|---|
| `create_order` | `amount`，`status`（可选） | 创建订单，归属当前用户 |
| `list_orders` | `status`（可选），`limit`（可选） | 普通用户只看到自己的，管理员看到所有 |
| `query_order` | `order_id` | 只能查自己的（管理员除外） |
| `add` | `a`，`b` | 两数相加 |

项目二：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/tools` | 列出工具 |
| POST | `/api/tools/<工具名>/call` | 请求体是工具参数；返回 `{"tool", "success", "data" | "error"}` |
| GET | `/health` | 健康检查 |

出错时的约定：未带令牌或令牌失效返回 401；连不上项目一或项目一返回协议错误返回 502；
工具自身执行失败（如订单不存在）返回 200 且 `success: false`。

## 新增一个工具

在 `mcp_server/orders.py` 里照着写一个带类型注解的函数即可，入参 schema 会自动生成：

```python
@tool(description="给订单备注")
def remark_order(order_id: int, note: str) -> dict:
    ...
```

参数类型支持 `int`、`float`、`bool`、`str`、`list`、`dict`。在函数里用 `current_user()` 取当前用户，
抛 `ToolError` 表示业务失败。有默认值的参数是可选参数。

## 环境变量

| 变量 | 项目 | 默认值 | 说明 |
|---|---|---|---|
| `JWT_SECRET` | 一 | 无（随机生成） | 签名密钥，至少 32 字节。多进程部署必须显式设置，否则各进程互不认可令牌 |
| `DATABASE` | 一 | `instance/mcp_demo.db` | SQLite 文件路径 |
| `MCP_PATH` | 一 | `/mcp` | MCP 端点路径 |
| `MCP_SERVER_URL` | 二 | `http://127.0.0.1:8001/mcp` | 项目一的 MCP 地址 |
| `MCP_CLIENT_CREDENTIALS` | 二（命令行） | `~/.mcp_demo_credentials.json` | 命令行保存令牌的文件 |

## 测试

```bash
python -m pytest
```

38 个用例：认证与用户系统、工具注册、MCP 端点的 JSON-RPC 行为，以及集成测试
（把项目一真正跑起来，用项目二的客户端、REST 服务和命令行去调用）。

## 目录结构

```
mcp-demo/
├── mcp_server/              项目一
│   ├── app.py               应用入口：配置、注册蓝图、初始化数据库
│   ├── wsgi.py              gunicorn 入口
│   ├── auth.py              用户系统、JWT 签发与校验、/api/auth/*
│   ├── db.py                SQLite 建表与连接管理
│   ├── mcp_endpoint.py      /mcp：Streamable HTTP 传输层（JSON-RPC）
│   ├── tools.py             工具注册表
│   └── orders.py            订单工具
├── mcp_client/              项目二
│   ├── app.py               REST 服务：校验令牌格式后转发
│   ├── wsgi.py              gunicorn 入口
│   ├── client.py            MCP 客户端封装（基于官方 mcp SDK）
│   └── call.py              命令行
├── tests/
├── requirements-dev.txt     两个项目的依赖 + pytest
└── README.md
```

## Docker Compose 部署

整套应用（PostgreSQL + 三个后端 + 前端）用 `deploy/` 下的一条命令起：

```bash
cd deploy
cp .env.example .env      # 填好 JWT_SECRET 和 DEEPSEEK_API_KEY（密钥不入库）
docker compose up -d --build
```

然后访问 `http://localhost:8080`（前端，整套应用的唯一入口）。

服务组成：

| 服务 | 说明 | 宿主机端口 |
|---|---|---|
| `db` | PostgreSQL 17，两个库：`mcp_demo`（项目一）、`mcp_demo_agent`（项目三） | 127.0.0.1:5432 |
| `migrate-server` / `migrate-agent` | 一次性服务：启动前把两个库分别 Alembic 迁移到 head | — |
| `server` | 项目一：MCP 服务端 + 用户系统 | 不开放 |
| `client` | 项目二：调用 MCP 的一方 | 不开放 |
| `agent` | 项目三：AI agent 服务 | 不开放 |
| `web` | 前端：nginx 托管静态产物并反向代理 `/api` | 8080 |

后端只在 compose 网络内通过服务名互访（容器内都是 8000）；`/api/auth/*` 由 nginx 转给
`server`，其余 `/api` 转给 `agent`。数据放在命名卷 `db-data` 里，首次初始化时
`deploy/postgres/init/` 下的脚本会建出 `mcp_demo_agent` 库。

常用操作（都在 `deploy/` 下执行）：

```bash
docker compose up -d db    # 只起数据库（跑测试用）
docker compose logs -f web # 看日志
docker compose down        # 停止并删除容器（数据卷保留）
docker compose down -v     # 连数据卷一起删（清空全部数据）
```

## 已知限制

- `/mcp` 是无状态、只提供 tools 的服务端：不支持服务端主动推送（SSE 长连接）、进度通知、resources、prompts。
  需要这些时改用官方 SDK 的服务端实现（`mcp.server.mcpserver.MCPServer`）。
- 项目二每次调用都会新建一次 MCP 连接（握手两跳 + 调用一跳），高频调用时应改成连接复用。
- 用户系统是演示规模：没有登录限流、邮箱验证、找回密码；生产环境令牌必须走 HTTPS。
- SQLite 适合单机小规模；多机部署换成正式数据库，并把 access token 换成 RS256 签名以便多个服务校验。
