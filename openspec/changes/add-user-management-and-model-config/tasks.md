# Tasks

## 1. 用户管理（Hub Server + 前端）

- [x] 1.1 TDD：`tests/test_admin_users.py`——非管理员 403、列表不含密码哈希、改角色、删用户（级联 + token 失效）、改/删自己 400、最后一个管理员保护。实现 `hub-server/hub_server/admin.py`（blueprint + before_request 403 + 服务层保护），`app.py` 注册。
- [x] 1.2 前端 `/users` 页（表格 + 角色下拉 + 删除确认）、路由守卫 `meta.admin`、顶栏 admin 入口；`npm run build`。

## 2. 模型配置存储与拉取（Hub Server）

- [x] 2.1 Alembic 迁移：`model_configs` 单例行（base_url / api_key_cipher / model / reasoning_effort / updated_at）；`hub-server/hub_server/model_config.py`：Fernet 加解密（密钥从 JWT_SECRET 派生）+ 读取（解密失败按未设置处理并记日志）+ 脱敏。
- [x] 2.2 TDD：`tests/test_model_config_admin.py`——保存/读取（key 脱敏）、空 api_key 保存=保持旧值、未配置回退、`GET /api/model-config/current`（登录用户可读，含解密 key 供 agent 用，非明文回显给管理页——管理页用脱敏字段）。实现 `POST /api/admin/model-config`、`GET /api/admin/model-config`、`GET /api/model-config/current`、`GET /api/model-config/options`（登录用户，model/effort 列表，无 key）。
- [x] 2.3 TDD：`POST /api/admin/model-config/test`——正确 Key 返回模型列表（mock 供应商 200 + effort 字段容错）、错误 Key 中文 401、网络失败 502、Key 为空 400。实现：requests 请求 `{base_url}/models`，超时 10s。

## 3. agent 接入配置（Tool Bridge转发 + agent 重构）

- [x] 3.1 Tool Bridge：转发 `GET /api/model-config/current`（Bearer 透传，响应加 5 秒内存缓存）。
- [x] 3.2 TDD：`agent-runtime/agent_runtime/model_config.py` 的 `resolve(session_override)`——有全局配置用之（合并会话覆盖）、无配置回退环境变量 + deepseek-chat、`openai.OpenAI` 每请求构造。`deepseek.py`：`chat()` 加 `model` / `reasoning_effort` 关键字参数（effort 非空才放 kwargs）；保留 `DeepseekError` 分类与既有测试不回归（`tests/test_agent_deepseek.py` 全过）。
- [x] 3.3 TDD：会话覆盖 API——`PATCH/GET /api/chat/<sid>/model-config` 与 resume 同形；覆盖后 LLM 收到的调用参数变化（fake 断言）、新会话回退全局、跨会话互不影响。`sessions` 表迁移加 `model_override` / `effort_override`。
- [x] 3.4 生产路径接线：`app.config["DEEPSEEK"]` 保持 callable 契约，内部改为 `resolve()` → 构造客户端调用（fake 注入路径不变，`tests/test_agent_chat.py` / `test_agent_resume.py` 全过）。

## 4. 前端

- [x] 4.1 `/settings` 页：表单（base_url / api_key 密码框占位显示脱敏值 / model 下拉 / effort 单选）+ "测试连接并拉取模型"（Key 空时禁用）+ 保存；模型列表存 Pinia 供会话切换控件用。
- [x] 4.2 ChatView / ResumeView 头部：会话级模型 + 思考等级切换控件（`GET /api/model-config/options` 有选项才显示；改动即 `PATCH` 会话覆盖，"新建会话"后回退显示全局值）；`npm run build` 无警告。

## 5. 验证与文档

- [x] 5.1 全量 `uv run pytest -q` 全绿（147 + 新增）；真实栈手工验收：管理员改模型 → 聊天生效（fake/真实各一次）；拉取模型列表（真实 Key）；会话内切模型互不影响；删用户后其会话 404。
- [x] 5.2 README：新增 /settings、/users 截图位说明 + 环境变量回退语义 + "JWT_SECRET 轮换需重存模型配置"。
