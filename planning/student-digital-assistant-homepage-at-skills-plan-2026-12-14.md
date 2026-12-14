# 学生端 Digital Assistant 对话首页与 @Skills 开发计划

日期：2026-12-14

状态：Planning / UX 评审后待实施；本文件仅定义设计与开发任务，不改业务代码。

基线：`c9bbd69 feat: expand student digital assistant workflows`

## 1. 目标

把学生登录后的 `/student`「我的学习」首页从数据仪表盘改成 **GradeLogy 品牌的对话式学习主页**：

1. 首屏以对话为中心，采用 DeepSeek 原生 Dialog 页的交互范式：欢迎语、示例问题、中央对话区、底部输入框；**不复制 DeepSeek 标识、商标、颜色资产或精确页面**。
2. 学生可在输入框中键入 `@` 搜索技能，也可从输入框旁的下拉菜单浏览、选择技能；选择后进入该技能的对话草稿，不自动发送或运行 AI。
3. 技能执行复用当前学生可见的 API、服务、权限和确认流程；聊天模型不直接拥有任意 MCP/数据库工具。
4. 保留系统内已开放的作业、题库、错题本、薄弱点、专属练习和记忆卡片入口；它们成为对话技能、结果动作或二级导航，而不是被删掉。

本规划承接[学生端助手工作流计划](student-digital-assistant-workflow-plan-2026-12-13.md)：那里已盘点当前学生能力并接入图片录题、单科薄弱点、错题选择/复习状态、个人卡片建议。本计划只定义新的 **对话首页壳层与技能选择系统**，不重做这些领域服务。

## UX 评审结论（Gemini 3.8 Flash，2026-12-14）

总体为 **Conditional Go**：对话首页和技能选择方向可行，但开发前需把以下三项列为 P0：

1. **任务时效不退位**：逾期/临近截止的作业不能藏在折叠项中；有紧急任务时首屏必须显示“任务哨兵条”并可一键打开作业。
2. **必填参数不靠占位文字**：如 `@单科薄弱点` 需要结构化学科槽位，`@图片录题` 需要真实文件与课程选择；参数缺失时禁用发送，不让学生靠拼写或手工改模板凑请求。
3. **技能只做辅助，不制造学习事故**：自然语言旁路、业务页浮窗和原导航保留；空态推荐必须基于本人实际数据；教师/管理员的 MCP 权限不因学生 UI 改造而扩展。

P1 同时纳入中文 IME/全角 `＠`、移动软键盘与底部导航避让，以及“业务页就地答疑 / 首页全局复盘”的上下文分流规则。界面面向学生统一称“学习技能”或“快捷指令”，不显示 MCP、Agent、Function Calling 等技术术语。

## 2. 现状与约束

### 2.1 现有学生入口

- 登录后 `/` 按角色转到 `/student`；`student_home()` 目前组装待交/逾期任务、课程讲次、校内考试、薄弱点和错题统计。
- 学生主导航由 `templates/_portal_nav.html` 提供，桌面有学习、校内试卷、校外题库、错题本、专属题库、专属卡片、薄弱点；移动主导航容量为 5 项，其他入口放在“更多”。
- `_assistant.html` 在登录后的全站 Shell 中挂载右下角浮窗；`static/assistant.js` 管理文本聊天、当前题上下文、英语变式、错题选择、卡片候选和工作流动作。
- 对话按当前标签页/用户保存在 `sessionStorage`，不是服务端历史；新对话会清理本标签页上下文。首页变成全屏对话时沿用该隐私/生命周期，MVP 不新增服务端聊天记录。

### 2.2 MCP、聊天工具与“技能”的边界

代码中已有三种不同概念，设计时不得混为一个权限接口：

1. **网页助手工具**：`utilities/assistant.py` 的 `STUDENT_TOOLS`，由 `/assistant/chat` 的 OpenAI function-calling 循环调用，包括 `my_pending`、`my_wrong_questions`、`my_weak_points`、`my_similar_questions`、`search_my_library_questions` 和 `my_library_question` 等。部分个人写操作则由专门的学生 API 接收 CSRF 请求，并不属于模型工具。
2. **MCP 服务**：`mcp_server.py` 与可选 `mcp_http_routes.py` 目前只接受教师/管理员身份；不能因为学生 UI 有 `@` 菜单，就把教师/管理员 MCP 工具或整套 MCP transport 开放给学生。
3. **本规划的 @Skill**：学生界面的受控工作流别名/入口，是一层 UI 与服务端 registry，不是原始 MCP tool name，也不代表新增身份、独立 Agent 或任意数据库权限。每个 skill 映射到有限的学生工具/共享服务/API，并声明只读/写入、必需上下文、角色和确认方式。

**架构决定**：第一版仅把 `skill_id`（如 `subject_weakness`）发送给 `/assistant/chat`；服务端按登录学生从 registry 解析技能、注入有限指令/工具白名单，再调用当前学生助手能力。拒绝未知 ID、教师/管理员越权、模型输出的 skill 名称，以及客户端提供的 user/student ID。MCP transport 本身不改权限。

## 3. 首页信息架构与交互

### 3.1 页面骨架

```text
学生 Portal Shell（保留侧栏/顶栏/移动底栏）
└─ /student · 学习助手 Dialog 首页
   ├─ 品牌欢迎区：GradeLogy 标识 + “今天想先解决什么？”
   ├─ 任务哨兵条：仅有逾期/24 小时内截止任务时高亮显示
   ├─ 对话空态：精选的 3–5 个任务示例/快捷技能
   ├─ 我的学习概览：可折叠的待交、待复习、薄弱点与近 7 日新增摘要
   ├─ 对话记录：当前标签页会话；AI 回答、工具轨迹、真实数据卡片、确认动作
   └─ Composer（靠近视口底部）
      ├─ [+/附件] 图片录题入口
      ├─ [@ 技能] 下拉菜单 / 输入 @ 搜索
      ├─ 已选“学习技能”chip + 结构化必填参数槽
      ├─ 多行文本输入
      └─ 发送
```

- 桌面最大内容宽度建议 800–900px，欢迎区与空态保持中心对齐；对话开始后记录区滚动，composer 固定/粘滞在主内容底部，不遮住最后一条消息。
- **任务哨兵条**放在欢迎区上方：有逾期或 24 小时内到期未交作业时醒目显示数量、最早截止项和“打开作业”；没有紧急项时静默收拢，不制造红色警报。未来 7 天任务仍能从概览/`@作业待办`查看，不能因为改首页而丢失。
- 空态 3–5 个示例必须由学生本人可见的数据生成：没有错题时推荐“如何录入第一道错题”；有逾期时优先“查看待交作业”；有薄弱点且样本足够时才推荐单科分析。无数据时不显示虚构的学段/学科示例。
- 移动端需避让安全区和 portal 底部导航；输入聚焦时 Composer 随键盘可见。若 `visualViewport` 可用，以其计算键盘上沿；键盘开启时隐藏底部导航并保存恢复状态，键盘关闭后再恢复，避免双层固定控件。
- 使用 GradeLogy 当前浅色设计 token，保持安静、可信的学习空间；DeepSeek 仅作对话布局与操作范式参考。
- “当前模型”、AI 生成/请核对、工具正在查询、超时/失败和空结果状态仍可辨识；不把普通自然语言链接伪装成结构化写操作。

### 3.2 首页原有能力如何保留

本规划替换的是 `/student` 的**首页主体和首屏优先级**，不是删除学生业务：

- 课程、作业、校内试卷、题库、错题本、薄弱点、个人练习题库、记忆卡片的路由与功能保留。
- Portal 桌面导航继续保留学习相关目的地；移动主导航仍控制在 5 项，其余放进“更多”。`/student` 主导航标签改成“学习助手”；完整的原仪表盘/课程表迁到 `/student/dashboard`，并从“更多”中提供“学习概览”入口。
- 原首页摘要迁为对话空态下的“我的学习概览”折叠块/侧栏摘要，至少保留待交作业、逾期、待复习题、薄弱点和 7 日新增数字；对话首屏不重复铺满仪表盘卡片。
- **逾期/24 小时内截止任务不折叠隐藏**：以任务哨兵条首屏提示；非紧急的近期任务和详细课程表由“学习概览”入口进入 `/student/dashboard`。
- 原 `/student#student-homework` 是现有结构化工作流动作目标。新首页保留一个可展开的本人待办摘要 `<details id="student-homework">`，hash 命中时自动展开/滚动；课程全表、考试列表、全部首页指标在 `/student/dashboard` 保留。对应 action builder 与旧书签测试都需覆盖。
- 未绑定任何技能时仍支持自由文本的学生/学科问题；技能是可选的快捷路径，不是输入门槛。
- **上下文分流**：在错题本/校内试卷/题库详情页点“带题问助手”时，保持原页面的就地浮窗，不强制跳首页；首页技能负责全局复盘与规划。浮窗可提供“在学习助手首页继续”动作，在同标签导航并从现有 `sessionStorage` 恢复当前题/对话；不把题目正文或聊天写入 URL。

### 3.3 `@` 选择器与下拉菜单

两种入口操作同一个 skill selector：

1. 输入 `@` 时，在光标附近显示可搜索的命令菜单；输入名称继续过滤，例如 `@薄弱`。
2. 点 composer 左侧“技能”按钮打开同一个菜单；可按“学习诊断 / 错题复盘 / 练习拓展 / 课程任务”分类。
3. 选择后将自然语言别名显示为 chip（例如 `单科薄弱点`），而不是把复杂 tool name 暴露给学生；可点 `×` 移除或切换。
4. 选择后按 registry 显示**结构化参数胶囊槽**：如 `[学科：选择 ▼]`、`[课程：选择 ▼]`、`[待处理图片]`。选项来自当前学生可见上下文；参数以结构化 state 发给服务端，不从自然语言占位符正则猜值。
5. 必填参数未完成时发送按钮禁用，并在槽位旁说明还缺什么；参数可移除/改选，不清空学生正文。参数齐全后，可在文本框填入可编辑的提示草稿；**仍不自动调用 AI**，由学生点击发送。
6. MVP 每条新消息最多激活一个 skill，防止不同工具链意外叠加；后续如支持组合 skill，需重新做权限和冲突规则评估。

**键盘和输入法要求**：`@` / 全角 `＠` 菜单支持上下键、Enter 选中、Escape 关闭、点击外关闭、Tab 可达；`compositionstart` 到 `compositionend` 之间，Enter 只提交 IME 候选、不发送消息，方向键不切换技能；编辑正文中间的 `@` 时只替换该 token 区间，保留前后文字与光标。菜单应有 `role=listbox/option` 或等价可访问语义、当前项 `aria-selected`、44×44px 触控热区与 `prefers-reduced-motion` 支持。

## 4. MVP Skill Registry

第一版从已实现且学生本人可访问的工作流开始。下表的 `skill_id` 是开发标识，学生看到的是自然语言别名；底层是否调用 OpenAI function tool、只读函数或既有 REST API 由 server registry 决定。产品文案只使用“学习技能/快捷指令”，不显示 MCP、Agent 或 function-calling。

| skill_id | 显示名 / alias | 必要上下文 | 允许的承接与执行 |
|---|---|---|---|
| `wrong_question_review` | `@错题复盘` / `@错题` | 可选来源/学科；可选已勾选的本人错题 refs | `my_wrong_questions`，结构化勾选、只读比较；个人复习状态写入仍走现有显式确认/API |
| `subject_weakness` | `@单科薄弱点` / `@薄弱点` | 必选本人可见学科 | `my_weak_points(subject)` + `my_wrong_questions(subject)`；显示已有事实、样本量与题目证据，不得凭标签确诊 |
| `similar_questions` | `@找相似题` / `@相似题` | 当前已授权题或先让学生选/定位题 | `my_similar_questions`；只返真实题库链接、出处与理由，不自动收录 |
| `capture_wrong_question` | `@图片录题` / `@录入错题` | 一张支持格式图片 + 本人课程；文字描述可选 | 通过已有 OCR upload route；先显示课程/文件/AI 处理说明，再让学生确认；失败保留草稿 |
| `memory_card` | `@记忆卡整理` / `@专属记忆卡` | 当前本人错题；必要时要求补录回忆/错因 | 复用现有系统卡查重 stage → 生成缺口候选 → 编辑 → 显式采纳；不提供“模型直接覆盖卡片” |
| `homework_tasks` | `@作业待办` / `@课程作业` | 可选课程 | `my_pending` / `my_lectures` / `my_report`；只读，并用结构化安全动作跳至本人作业页 |
| `library_lookup` | `@题库定位` / `@找一道题` | 学科/试卷/题号/特征可逐步补充 | `search_my_library_questions` 后再由学生确认候选并用 `my_library_question` 读取；不猜题、不编链接 |

### 4.1 Registry 数据结构（规划接口）

建议新增 `utilities/student_assistant_skills.py`，明确字段而非散落在模板/JS：

```python
SkillDefinition(
    id="subject_weakness",
    label="单科薄弱点",
    aliases=("薄弱点", "单科分析"),
    category="学习诊断",
    role="student",
    required_context=("subject",),
    parameters=(SkillParameter(
        id="subject", label="学科", type="enum",
        options_source="student_assistant_context.subjects", required=True,
    ),),
    allowed_tools=("my_weak_points", "my_wrong_questions"),
    side_effect="read",
    confirmation=None,
    result_actions=("navigate",),
)
```

服务端 schema 校验以 registry 为准；菜单的 `label/aliases/category/parameters` 作为 student-scoped 配置下发，不返回 API key、内部 server URL、原始 MCP tool schema 或 teacher-only skill。参数定义至少包括 `id/label/type/required/options_source/validation_hint`，不能让 LLM 编造课程或学科选项。图片附件自身作为 File state 管理，不序列化进 `skill_args`。

对于图片录题/卡片采纳等服务端 API 工作流，registry 明确标 `write/ai_cost` 和确认点，由控制器负责再次确认及已有的 owner/CSRF/限额校验。Skill chip 只是呈现所选模式，不是执行授权。

## 5. 对话请求契约与兼容原则

建议新增学生专属可选请求字段：

```json
POST /assistant/chat
{
  "messages": [{"role": "user", "content": "请按我最近的错题分析数学薄弱点"}],
  "skill_id": "subject_weakness",
  "skill_args": {"subject": "数学"},
  "question_url": ""
}
```

- `skill_id` 必须经学生 registry 白名单验证；未知 id、非 student 角色携带 student skill、非法 `skill_args` 返回明确 4xx，不静默忽略/降级为无约束调用。
- 学科、来源、课程值从服务器返回的当前学生可见候选中校验。请求不接受 `student_id/user_id` 作为身份；身份只取当前登录 session。
- Composer 端必填槽未完成时不发送；服务端仍独立校验，缺参回 `400/422` 并返回可呈现的 `field_errors`，前端保留正文、skill chip 与已选参数。
- `assistant.reply()` 接收服务端解析后的 `skill_id`/允许工具列表；选中 skill 时只向该轮模型暴露它列出的工具。自由聊模式沿用当前 student tool set。不是让模型先调用任意 skill 再由客户端猜测其结果。
- 选中技能的 `skill_id`、规范化 args、实际工具 trace 可在对话请求日志中记录为元数据；不记录图片 base64，不把整段聊天写进通用 MCP trace。若既有 `activity_log` 不适合保存 skill 元数据，新增脱敏字段/摘要而不是复制正文。
- 原 `/assistant/chat` teacher/admin JSON 协议、工具集合、Markdown renderer 和 MCP transport保持兼容；若不能在不改变多角色协议的情况下复用，增加 student-scoped adapter，不向共享工具表盲目增加写工具。
- 现有 `actions`、`selections`、`question_url` 和 sessionStorage 上下文须向后兼容；普通 Markdown 链接仍新标签打开，结构化动作仍只从服务端 allowlist trace 构造。
- 输入框的纯文本 `@alias` 是 UI 语法，不作为安全凭证。最终发到服务端的是规范化 `skill_id`，并由服务端再次校验；模型输出中的 `@` 不触发 tool。

## 6. 技能菜单状态与对话状态

### 空态 / 草稿 / 已发送

- **空态**：欢迎标题、示例问法、技能入口、附件入口；不请求 AI、不加载题目正文。
- **已选 skill / 草稿**：skill chip 和必需参数以结构化 state 保存；文本仍可编辑；移除 chip 不清空正文。每条发送消息最多携带一个 `skill_id`；成功发送后该轮 skill 归档在消息上，composer 默认回到自由聊天，避免技能意外粘滞到下一轮。
- **发送中**：冻结重复发送，显示所选技能名称和必要进度文案；不展示模型内部 chain-of-thought，只显示工具级状态与结果。
- **完成/失败**：回执包含工具来源、结果链接、错误可重试；遇到权限失效重新拉取上下文，不把旧 ID 自动换成其他题。
- **新对话**：清除当前 tab 的消息、选中 skill、待上传 File 与旧选题，不清除已经显式写入的错题/卡片；服务端不保存完整聊天历史。

### 首屏任务哨兵与数据感知示例

- `student_home()` 已有 `overdue_tasks`、`due_soon_tasks` 与课程摘要，第一版复用这些可信服务端结果；不另写一套截止日期算法。
- 定义哨兵优先级：存在逾期未交时显示最早到期逾期项；否则存在未来 24 小时内未交任务时显示最早项；其他未来 7 天任务显示计数/可展开列表，不使用危险色。
- 哨兵动作必须指向经 `url_for` 生成的本人作业详情。用户 dismiss 只收拢本次提醒，不更改提交状态；刷新后的是否恢复由产品再定，不保存“已看过/已处理”的伪状态。
- 欢迎例子从本人轻量统计计算，不调用模型：有逾期 → `@作业待办`；有错题 → `@错题复盘`；有薄弱点 → `@单科薄弱点`；没有错题但已选课程 → `@图片录题`；尚未选课 → “怎样开始题库练习/怎样加入课程”。不展示未选学科，不声称 AI 已分析，也不推荐当前无法满足必需参数的技能。

### Composer 参数槽与移动端焦点状态

- `subject_weakness` 的参数槽用现有 `/student/assistant/context` 学科列表；最终请求同时发送 `skill_id` 与校验后的 `skill_args.subject`，不是把选项只拼进 prompt。
- `capture_wrong_question` 在选择文件后显示本人课程槽、文件预览与上传影响说明；缺文件/课程时禁用“识别并录入”；移除文件/取消后保留自然语言正文。
- `similar_questions` / `memory_card` 依赖已授权当前错题时显示上下文 pill；没有题目时以一个澄清问题引导选题/定位，不让模型用错误的最近题替用户选。
- 当输入框聚焦时隐藏移动底栏；优先使用 `visualViewport` 计算 Composer 与 `@` 菜单位置，键盘关闭后恢复导航；不支持该 API 的浏览器用 `position: sticky` 与可滚动菜单降级。
- 键盘状态机明确 `idle → @menu → selected → composing → sending → result/error`；IME composition 期间不接管 Enter/方向键。必填参数错误时聚焦首个无效槽并由读屏播报。

### 首页历史与快速入口

- MVP 沿用已有 `sessionStorage` per-user/per-tab 会话；不新增聊天云端历史、跨设备同步、自动总结记忆或聊天全文日志。会话 schema 增加可选 `skill_id` 元数据并保留当前旧版 `{role,content}` array 读取兼容；File 对象只保留内存、不写入 storage。
- 欢迎空态例子从 registry 生成，与下拉菜单使用同一数据源；避免两个地方的 skill 清单不一致。
- 提供可折叠“我的学习概览”或侧栏快捷区，显示当前首页的课业/错题/薄弱点概要；点击后填草稿或打开原业务页，不在页面加载时批量读敏感数据。
- 若来自 `/student#student-homework`，自动展开兼容作业摘要；对应 workflow action、`_portal_nav` 和历史书签需加入路由回归。

## 7. 分期实施与文件边界

按可验收的纵向切片推进；学生学科写入、上传与 assistant 共用文件必须串行集成。当前工作树仍有此前本地更改，实施时只 stage 本期明确文件，不回滚/覆盖其他内容。

| 阶段 | 交付 | 文件候选 | 验收重点 |
|---|---|---|---|
| P0：体验/契约冻结 | 评审 Wireframe；冻结首发技能、registry 字段、结构化参数槽、请求 schema/side-effect；冻结 Task Sentinel 的逾期/24h 规则与首页兼容锚点 | 本 planning、`docs/student.md`、新增 skill contract tests | 首发 7 个 skill（错题复盘、单科薄弱点、相似题、图片录题、记忆卡整理、作业待办、题库定位）；`/student#student-homework` 与所有原入口有兼容规则；空态示例按数据映射、不调用 AI |
| P1：对话式学生首页 | `/student` 成为全页对话首页，不与浮窗重复实例化；`/student/dashboard` 保留现有完整仪表盘/课程表；其它学生业务页仍保留就地浮窗；首屏加任务哨兵和概览折叠区 | `app.py` 抽取复用的 student-home context 并增加 dashboard route；新增 `templates/student_assistant_home.html`；保留当前 `templates/student_home.html` 作为 dashboard；`templates/base.html` 条件 include；新增 `static/student_assistant_home.css/js`；必要的 `_portal_nav.html`；`tests/test_student_assistant_home_routes.py`、`tests/test_student_assistant_home_ui.py` | 有逾期/24h 任务必在首屏；完整课程/考试表仍由 `/student/dashboard` 到达；`/student#student-homework` 自动展开首页摘要或兼容跳转；桌面/390px 无溢出；空态无模型请求 |
| P2：Skill Registry 与 `@` picker | 安全下发 student-scoped skill metadata；键入半角/全角 @、菜单按钮、搜索/分类、chip、结构化 Parameter Pills；缺参禁用发送 | 新 `utilities/student_assistant_skills.py`、`app.py` student skills API、`templates/_assistant.html`、`static/assistant.js` 与 `static/student_assistant_home.css`、registry/API/UI tests | unknown ID/非学生 4xx；required args 从本人可见数据取值；IME/光标/键盘、移除/改选均无损；选择技能不发请求 |
| P3：只读 Skill Adapters | 支持错题复盘、单科薄弱点、相似题、作业待办、题库定位；选择 skill 后缩窄工具并返回结果卡/安全动作 | `app.py` `/assistant/chat` student adapter、`utilities/assistant.py`、action builder、`static/assistant.js`、路由/工具 tests | 每项从本人真实服务取数；对照无 skill 的自然语言模式；不造链接、不显示他人数据；school/exam 与教师判定严格分开 |
| P4：图片与个人卡片技能接入 | `@图片录题` 与 `@记忆卡整理` 有上下文要求和分段确认；利用现有 upload/card-suggestion routes，不复制业务逻辑 | 当前已扩展的 `_assistant.html`/`assistant.js`/`student_manual_question_upload`/`student_card_suggestion_routes` 的新 Dialog 适配；service/API regression tests | 选择图片后明确课程/AI/入库影响；查重、候选、采纳各自显式操作；不支持图片时保留当前业务页 fallback |
| P5：回归与验收 | 角色/技能/首页/作业接力全矩阵；桌面、键盘、中文 IME、移动软键盘/底栏、接口失败与无 AI 配置 | 新的 skill matrix tests、学生 assistant E2E；已有学生核心回归 | 至少 390×844 与 1440px；可键盘完成 `@`、参数槽、发送/取消；IME 不误发；非授权状态不泄露/不写入 |

### 开发顺序与并行边界

1. **先冻结 P0 契约，不并行碰共享文件**：定稿 Wireframe、Task Sentinel 规则、skill registry schema、skill/args 请求字段和必填槽 DOM/state contract；同时更新 `#student-homework` 兼容决策。
2. **P1 首页壳层**：`app.py` 先提取共享 dashboard context；新增 `/student/dashboard` 继续渲染旧仪表盘；再把 `/student` 指向全页 Dialog。`base.html` 只在 `/student` 不加载浮窗；业务页仍由 `_assistant.html` 提供浮窗。
3. **P2 两个互不重叠工作包可并行**：A 只改新 `utilities/student_assistant_skills.py` 与独立 registry tests；B 负责 `_assistant.html`、`assistant.js` 页面模式/picker，以及全页模板/CSS/JS 和 UI contract tests。B 不改 `app.py`、`assistant.py`、`base.html` 或 `_portal_nav.html`；主开发者串行接入路由、工具 allowlist 与全局模板条件。
4. **P3/P4 后端与工作流串行集成**：统一修改 `/assistant/chat` 适配、工具 allowlist、全页/浮窗共用消息状态；图片录题/记忆卡复用既有服务，避免另一进程同时改 `app.py`、`assistant.js` 或 `templates/base.html`。
5. **合并后一次完整回归**：先定向测试 registry/API/IME contract、学生现有 assistant/上传/卡片/作业集合；无失败后串行跑完整 pytest 和浏览器桌面/窄屏 E2E；通过后再提交整组变更。工作区原有未提交文件不得 reset、清理或顺手纳入。

### 首发边界

- 首页改造不是一次性重写整套学生工作台；课程作业提交、组卷、复杂试卷多选、打印和批量管理先保持原页面，用技能准备上下文后跳转。
- 不引入 MCP 账号切换、不为学生打开当前 `mcp_server.py`；不把 `BANK_TOOLS`、teacher/admin tools 或 `MCP_ONLY_TOOLS` 给学生 picker。
- 不做“自动执行所有计划”的 agent loop；每轮只选一个 skill，必要信息缺失就问，持久化操作不因自然语言“帮我弄一下”自动触发。
- 不在 URL 放消息、图片 base64、答案、学生 ID 或 skill 私有状态；媒体上传继续使用现有学生限频、本人课程、文件校验和 CSRF 路由。
- 不改变当前 AI 结果模型标记、内容风险提示、调用日志脱敏和使用量记录。

## 8. 验收清单

### 产品与路由

- 学生登录 `/` 后仍到 `/student`；该路由显示 Dialog 首页，刷新后同 tab 恢复其原会话，点“新对话”只清当前会话。
- 首页可从 portal nav、欢迎空态和移动导航重新到达；错题本、薄弱点、题库、校内卷、个人练习和卡片原入口仍可独立完成任务。
- 所有原生首页计数/逾期/课程作业数据保留为轻摘要/可展开摘要或现成次级页面；`/student#student-homework` 不成为失效锚点。
- 存在逾期/未来 24h 未交任务时，Task Sentinel 首屏可见、数值/最早截止项正确且可开本人作业；无紧急任务时不显示危险色空警报。
- 空态推荐由本人数据决定：没有错题/选课时不会推荐不存在的学科/试卷；欢迎例子点击只填草稿，不自动请求。

### Skills

- 逐一验证首发 registry alias、必要参数、允许工具、side-effect 和目标路线；同一 skill 从 `@` 与 dropdown 选择得到相同请求契约。
- skill selection 与参数填写只编辑草稿，不请求模型；发送后 trace 显示所选技能和真实调用工具。
- 未登录、非 student、错误 skill、越权 `skill_args`、过期题目、跨学生 source refs 都被拒绝；普通自由提问仍可用。
- 图片录题、批量状态更新、卡片 AI 语义查重/生成/采纳分别有准确的确认时机；取消后不请求/不写入。
- 必填 `subject/course/file/question_ref` 缺失时发送按钮禁用；人工篡改请求仍被 server schema 拒绝并保留输入。

### 可访问性和失败恢复

- `@` suggestions 全程键盘可达，中文 IME 组合输入不会误触发；选择菜单焦点不会丢失，屏幕阅读器能读出类别/选中项/错误。
- 全角 `＠` 与半角 `@` 等价；正文中段插入 skill 后仅替换触发 token，前后文字和光标位置可验证；所有菜单/Chip/发送热区至少 44×44px。
- 无 AI 配置、OCR 限频、网络断开、CSRF 过期、结果权限过期时均提供具体错误和原前台入口；失败不假报成功。
- 普通路径链接与流程按钮保持不同打开行为；深链目标通过同源/path allowlist 验证。
- Mobile 390×844 软键盘开启时底栏隐藏、Composer 在键盘上沿可见、菜单不被键盘遮挡；关闭后导航恢复；`visualViewport` 不可用时 fallback 布局仍可完成发送。

## 9. 测试方案

1. **纯 service**：skill ID 去重、alias collision、allowed tools、角色可见范围、required context、AI-cost/write classification。
2. **API**：学生/教师/管理员 response contract；未知/越权 skill；skill allowlist 限缩；request JSON 的 `skill_id`/args 校验；不调用未授权 tool。
3. **首页模板**：角色渲染、portal nav、学生首页空态、有消息态、首页数据摘要、`#student-homework` 兼容、旧浮窗不重复实例化。
4. **UI 局部**：`@` token 光标插入/替换、中文输入法 composition、键盘菜单状态、skill chip 移除、选择后不自动发送、附件状态与必要参数。
5. **领域回归**：`tests/test_student_digital_assistant.py`、`tests/test_student_assistant_workflow_actions.py`、`tests/test_student_manual_questions.py`、`tests/test_student_card_suggestions.py`、`tests/test_student_weak_points.py`、`tests/test_student_review_assistant.py`、`tests/test_student_activity_logs.py`。
6. **角色回归**：确保教师/管理员 `_assistant.html` 外观、tool list、登录默认页、`/assistant/chat` 字段和当前 MCP 服务均不发生意外改变。
7. **浏览器 E2E**：stub AI/零外网；桌面 1440×900、移动 390×844；测试 `@` 选择、自然语言旁路、错题 ref 过期、图片 OCR mock、卡片 stage token 过期、取消确认和原页面返回。

## 10. 指标与 rollout

- 观察学生选择 skill 的打开率/取消率、打字 `@` 与 dropdown 的使用比例、技能完成率、追问轮数、错误/权限拒绝、助手转前台完成率。
- 不以聊天消息数或模型调用数为成功指标；零模型请求的 skill picker/草稿打开属于预期，不为提高点击率自动发送或自动写数据。
- 第一批使用 feature flag `STUDENT_DIALOG_HOME_V1` 控制首页壳层；registry/API 可保守部署，老浮窗 fallback 独立保留。无 AI / flag 关闭时 `/student` 仍可显示已有学习摘要和导航。
- 先合成数据、本地 E2E、再人工验收；真实模型与生产流量启用需单独配置与授权，避免自动调用用户真实学生材料。
