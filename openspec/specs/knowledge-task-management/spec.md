# knowledge-task-management Specification

## Purpose

让知识库入库变成可排队、可观察、可重试的后台任务：用户批量上传后立即拿到任务编号，在任务中心查看状态、进度和错误，并可取消或重试，避免同步上传阻塞请求和页面。

## Requirements

### Requirement: 异步上传创建任务

知识库 SHALL 提供异步上传端点，接收一个或多个文件，完成扩展名/大小/去重校验后创建 `queued` 文档与任务并立即返回 202；请求内 MUST NOT 执行解析或 embedding。

#### Scenario: 单文件异步上传

- **WHEN** 用户向 `POST /api/knowledge/bases/<id>/documents/jobs` 上传一个合法文件
- **THEN** 系统返回 202 与 `job_id` / `document_id`，任务状态为 `queued`

#### Scenario: 多文件批量上传

- **WHEN** 用户一次上传多个合法文件
- **THEN** 每个文件生成独立任务，响应包含全部任务编号，任一任务后续失败不影响其他任务

#### Scenario: 校验失败不创建任务

- **WHEN** 上传包含图片、旧版 Office、未知扩展名或超过 20MB 的文件
- **THEN** 系统返回对应 4xx 错误，且不创建文档或任务

#### Scenario: 重复内容去重

- **WHEN** 同一知识库中已存在相同 checksum 的 ready 文档
- **THEN** 系统返回已存在的文档/任务信息，不重复创建任务

### Requirement: 任务生命周期与进度

任务 SHALL 在 `queued` / `running` / `ready` / `failed` / `cancelled` 之间流转，并记录尝试次数、切块进度、错误和开始/结束时间；失败或取消 MUST NOT 留下部分切块。

#### Scenario: 任务成功

- **WHEN** worker 完成解析、切块和 embedding
- **THEN** 文档与任务状态为 `ready`，记录切块数和完成时间

#### Scenario: 任务失败

- **WHEN** 解析、切块或 embedding 失败
- **THEN** 文档与任务状态为 `failed`，记录可读错误，已写入的部分切块被清理

#### Scenario: 进度可见

- **WHEN** worker 按批次处理切块
- **THEN** 任务的已处理/总切块数持续更新，用户可在任务中心看到进度

### Requirement: Worker 执行与恢复

系统 SHALL 使用独立 worker 进程消费任务，使用数据库原子领取（多 worker 不重复处理同一任务）；worker MUST NOT 阻塞平台启动，embedding 不可达时任务失败并记录原因而不是让进程崩溃。

#### Scenario: 原子领取

- **WHEN** 多个 worker 同时轮询
- **THEN** 同一任务只会被一个 worker 领取，其余 worker 继续领取其他任务

#### Scenario: 取消运行中的任务

- **WHEN** 用户取消一个 `running` 任务
- **THEN** worker 在当前 embedding 批次结束后停止、清理部分切块，并将任务置为 `cancelled`

#### Scenario: embedding 不可用

- **WHEN** worker 处理任务时 embedding 未配置或不可达
- **THEN** 任务置为 `failed` 并记录原因，worker 进程继续运行，平台其他功能不受影响

#### Scenario: worker 重启恢复

- **WHEN** worker 崩溃或被重启，存在长时间停留在 `running` 的任务
- **THEN** 后续 worker 能把 stale 任务恢复为 `queued` 或 `failed`，不会永久卡住

### Requirement: 任务查询与分页

任务列表 SHALL 支持按状态、知识库、文件名搜索和 `limit`/`offset` 分页，按创建时间倒序；MUST 只返回当前用户可读知识库的任务，管理员可查看全部。

#### Scenario: 分页查询

- **WHEN** 用户请求 `GET /api/knowledge/jobs?limit=20&offset=40`
- **THEN** 返回该页任务和总数，超出范围返回空列表而不是错误

#### Scenario: 状态与知识库筛选

- **WHEN** 用户按 `status=failed` 或 `kb_id=<id>` 查询
- **THEN** 只返回匹配的任务，并保留分页信息

#### Scenario: 权限隔离

- **WHEN** 用户查询其他用户的私有知识库任务
- **THEN** 该任务不出现在列表/详情中

### Requirement: 重试与取消

任务 API SHALL 支持失败/取消任务重试，以及排队/运行任务取消；重试 MUST 清理旧切块并重新排队，取消 MUST 幂等地转终态。

#### Scenario: 重试失败任务

- **WHEN** 用户对 `failed` 任务调用 retry
- **THEN** 任务回到 `queued`，尝试次数增加，旧切块被清理，worker 可再次领取

#### Scenario: 取消排队任务

- **WHEN** 用户取消 `queued` 任务
- **THEN** 任务立即变为 `cancelled`，不会再被 worker 领取

#### Scenario: 非法状态操作

- **WHEN** 用户对 `ready` 任务调用 cancel 或 retry
- **THEN** 系统返回 409，任务状态不变

### Requirement: 前端任务中心

知识库前端 SHALL 提供任务中心，支持多文件上传、任务列表/筛选/搜索/分页、进度与错误展示、自动刷新、单条/批量重试与取消，并能跳转到对应知识库/文档。

#### Scenario: 批量上传后查看任务

- **WHEN** 用户在知识库页选择多个文件上传
- **THEN** 页面立即提示已创建的任务数量，用户可进入任务中心看到每项状态与进度

#### Scenario: 失败任务处理

- **WHEN** 任务以 `failed` 结束
- **THEN** 任务中心显示错误原因和重试按钮，用户重试后状态回到 `queued`

#### Scenario: 运行中自动刷新

- **WHEN** 任务中心存在 `queued`/`running` 任务
- **THEN** 页面按固定间隔刷新任务状态和进度，离开页面后停止轮询

### Requirement: 兼容性与安全

异步任务层 MUST 不改变现有同步上传端点、文档检索和知识库权限；任务/worker MUST 只处理已上传文件，不执行脚本、宏或外部请求；任务 API MUST 有分页/批量上限。

#### Scenario: 同步端点保持可用

- **WHEN** 客户端继续调用原同步上传端点
- **THEN** 行为与文件格式/限制保持兼容，现有文档和检索不受影响

#### Scenario: 批量上限

- **WHEN** 用户一次上传超过配置数量的文件
- **THEN** 系统返回 400 并说明批量上限，不创建部分任务
