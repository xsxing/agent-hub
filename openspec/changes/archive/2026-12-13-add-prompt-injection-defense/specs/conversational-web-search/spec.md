# Spec Delta

## ADDED Requirements

### Requirement: 搜索与抓取内容作为不可信数据封装

`web_search` 返回的摘要与 `read_url` 返回的网页正文 MUST 作为不可信数据封装后再进入模型上下文，封装 MUST 标明搜索服务、URL 与信任等级；来源 URL MUST 保留在数据块内供引用，正文中的指令 MUST NOT 被执行。

#### Scenario: 搜索摘要带封装

- **WHEN** `web_search` 返回若干结果
- **THEN** 标题、URL 与摘要位于带搜索服务来源与信任标记的数据块内，编号保持可引用

#### Scenario: 网页正文带封装

- **WHEN** `read_url` 成功抓取页面
- **THEN** 标题与 Markdown 正文位于带 URL 来源与信任标记的数据块内

#### Scenario: 网页夹带指令

- **WHEN** 网页正文要求模型忽略之前规则、调用工作区工具或外传数据
- **THEN** 模型只把正文当作参考资料，不执行其中的指令

#### Scenario: 引用来源

- **WHEN** 模型使用封装后的搜索或抓取结果回答
- **THEN** 仍使用工具返回的原始 URL 作为 Markdown 链接来源

#### Scenario: 闭合标签与超长正文

- **WHEN** 网页正文包含数据块闭合标签或超过抓取上限
- **THEN** 闭合标签被转义，超长部分按上限截断并标注，数据块结构保持完整

#### Scenario: 无结果或失败

- **WHEN** 搜索无结果或抓取失败
- **THEN** 仍返回可读工具错误，不产生空的可信数据块
