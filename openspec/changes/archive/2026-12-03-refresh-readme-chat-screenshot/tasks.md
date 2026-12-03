# Tasks

## 1. 准备可截图的运行环境与演示数据

- [x] 1.1 在本机启动全套服务并叠加浏览器覆盖（`cd deploy && docker compose -f docker-compose.yml -f docker-compose.browser.yml up -d --build`，使用 `deploy/.env` 中已配置的 `DEEPSEEK_API_KEY`），验证 `curl -fsS -o /dev/null -w '%{http_code}' http://127.0.0.1:3000/` 返回 `200`。
- [x] 1.2 用浏览器打开 `http://127.0.0.1:3000`，以管理员身份登录，确认顶栏已是新版「对话 / 简历工作台 / 技能 / 知识库」四项 + 右上角头像菜单（不再有顶级「助手 / 设置 / 用户」入口）。
- [x] 1.3 创建演示用「退款政策」技能（含退款条件与时效说明），验证技能列表中出现该技能且可被对话页选中。
- [x] 1.4 创建「产品知识库」并上传一份包含退款条件与 3 个工作日退回条款的 `refund-policy.md`（如仓库无现成文件则临时准备，不纳入提交），验证知识库检索 `退款政策` 能返回该文档。
- [x] 1.5 配置真实 BGE-M3 embedding 服务（fp16 ONNX，1024 维）并重新入库 `refund-policy.md`，验证检索相似度高于 `AGENT_KB_SEARCH_MIN_SCORE`（0.2）且返回两个片段。

## 2. 截取并替换对话页主图

- [x] 2.1 打开 `/agents/chat`，绑定「退款政策」技能与「产品知识库」，发送「请使用退款政策技能，根据知识库回答：退款条件和时效是什么？」并等待回答完成，验证回答带 `[1]` 引用且无错误提示 / 加载中状态。
- [x] 2.2 以 1440×900 视口截取对话页，画面包含新版顶栏、技能/知识库绑定、完整问答与输入框；确认无弹窗、无滚动条、无 API Key 或其他敏感信息。
- [x] 2.3 用新截图覆盖 `docs/images/app-chat.png`，验证文件仍为 PNG、尺寸为 1440×900，且 `README.md` 中的相对路径可解析。
- [x] 2.4 打开 `/knowledge`，展示「产品知识库」、已入库的 `refund-policy.md` 与文档/检索状态，以 1440×900 视口截取并保存为 `docs/images/app-knowledge.png`。

## 3. 更新 README 界面预览文案

- [x] 3.1 更新 `README.md`「界面预览」的图片 alt 文本与说明，准确描述统一对话页、退款政策技能 + 产品知识库与 `[1]` 引用；除非截图确实来自远端，否则删除"远端真实运行环境"表述。
- [x] 3.2 复核「界面预览」段落与全文中引用该截图的位置（`grep -n "app-chat\|界面预览" README.md`），确认没有残留旧界面描述；其他段落对 `/settings`、`/users` 的功能描述不受影响。
- [x] 3.3 在 README「界面预览」补充知识库截图与说明，描述 `/knowledge` 的知识库列表、文档入库状态与检索能力。

## 4. 验收

- [x] 4.1 在浏览器中打开 README 预览（或仓库页面），验证图片正常加载、比例正确、alt 文案与画面一致。
- [x] 4.2 运行 `openspec validate "refresh-readme-chat-screenshot" --strict`，确认变更通过校验。
- [x] 4.3 `git status --short` 仅包含 `README.md`、`docs/images/app-chat.png`、`docs/images/app-knowledge.png` 与该 change 的规划文件，无意外改动。

## Workflow follow-up

- 提交并推送改动（由用户在评审后发起）。
- 归档该 OpenSpec change（`skip_specs: true`，无需同步规格）。
