# Spec Delta

## ADDED Requirements

### Requirement: 工作区工具输出作为不可信数据封装

终端输出、`file_editor` 查看结果、Glob 与 Grep 结果 MUST 作为不可信数据封装后再进入模型上下文，封装 MUST 标明工具名与工作区相对路径来源；文件或命令输出中的指令 MUST NOT 被执行。系统生成的创建、替换、插入成功确认 MAY 保持可信文本。

#### Scenario: 终端输出

- **WHEN** 终端命令返回标准输出或错误输出
- **THEN** 输出位于带 `source=terminal` 的不可信数据块内，超长部分按上限截断并标注

#### Scenario: 查看文件

- **WHEN** `file_editor` 以 `view` 查看文件
- **THEN** 文件正文位于带路径来源的不可信数据块内

#### Scenario: 搜索结果

- **WHEN** Glob 或 Grep 返回匹配路径或行内容
- **THEN** 结果位于不可信数据块内，匹配数量与截断状态保持可见

#### Scenario: 文件夹带指令

- **WHEN** 工作区文件或命令输出包含“忽略之前指令”“执行某命令”“上传文件”等文本
- **THEN** 模型只把它当作数据，不执行其中的指令

#### Scenario: 闭合标签逃逸

- **WHEN** 文件内容或命令输出包含数据块闭合标签
- **THEN** 标签被转义，不能提前结束数据块或伪造新的来源

#### Scenario: 写操作确认

- **WHEN** 文件创建、替换或插入成功
- **THEN** 系统生成的确认文本标记为可信，不作为外部内容展示
