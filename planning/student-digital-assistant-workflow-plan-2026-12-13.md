# 学生端数字助手承接前台工作流计划

> 与[英语错题变式 UX 计划](english-wrong-question-variant-ux-plan-2026-12-13.md)配套。目标是让学生可以从前台入口或数字助手进入同一业务流程，而不是把现有前台功能藏起来或强迫学生只用聊天。

## 产品原则

1. **双入口、同一能力**：前台导航、按钮、表单继续保留且可独立完成流程；数字助手提供自然语言入口和流程导航。两者最终调用相同业务服务、权限规则和状态数据。
2. **按任务选择承接方式**：助手能直接完成的，在对话中澄清、执行并展示结果；需要复杂选择、文件、长表单或精细编辑的，助手准备上下文后跳到现有页面继续。对话中应解释为什么跳转。
3. **聊天不是隐式授权**：只读查询可直接执行；耗费 AI 配额、生成持久化候选、保存练习、提交/修改/删除等操作，须用清楚的确认按钮确认动作和对象。模型不能凭自然语言猜测学生是否同意写入。
4. **助手不绕过产品规则**：学科、题目归属、本人权限、课程可见性和服务端校验对助手与前台完全一致。英语变式当前只开放英语，界面、助手和 API 三层一致限制。
5. **可退出、可继续**：随时可关闭助手，用前台完成同一流程；在助手与页面间跳转时，尽量保留源题、所选筛选和工作进度，但不将聊天全文或学生隐私放进 URL。

## 当前能力与缺口（代码核对）

- 学生端已有全局“学习助手”浮窗，跨学生页面出现；学生工具包含课程/作业/成绩/错题查询、相似题查找、库内题搜索和读取，属于只读工具。
- 当前**没有**学生变式生成/保存等流程工具；变式生成和个人练习保存由独立学生页面/API 承担。
- 题目卡片可以把站内题目上下文带入助手，但当前主要是预填提问草稿，由学生再发送；不等于助手已经会完成该工作流。
- 助手对话和题目上下文保存在当前标签的 `sessionStorage`；快捷提问只填草稿，不自动发送。助手生成的 Markdown 链接统一新标签打开，新标签不会可靠继承原标签的对话/工作流状态。
- `utilities/assistant.py` 的学生工具同时供网页助手和 MCP 使用；若新增写工具，可能无意扩大 MCP 能力。`/assistant/chat` 也是多角色共用接口，应尽可能不为单一学生工作流改动共享响应协议。

因此，先补齐“流程承接契约、同一服务复用、带上下文跳转”再扩张工具；不要把“助手能回答问题”误认为“助手能跑通工作流”。

## 工作流承接矩阵

| 任务类型 | 助手内直接互动 | 跳转前台 | 规则 |
|---|---|---|---|
| 使用说明、课程/作业/成绩/错题摘要 | 是：查询、澄清条件、总结并给可操作结果卡片 | 可选 | 使用学生本人只读工具；无权限数据不回答 |
| 找库内题、找相似题 | 是：澄清题源/考点，返回真实题目卡片、出处和理由 | 可选：“在题库查看” | 只查学生可见题库；不得把模型编题伪装成库内题 |
| 生成英语变式、保存至个人练习 | 是：选择题型/数量、显式确认生成、展示结果卡片、逐题/批量确认保存 | 可选：“在练习题库继续” | 只对英语开放；复用现有 AI 配额、学科校验和保存服务；AI 内容标注来源 |
| 选多题、上传答案/附件、编辑长表单、批量管理 | 部分：说明条件、收集可迁移的结构化意图、展示即将执行的摘要 | 是：打开对应现有前台表单 | 不用聊天文本替代用户对题目/文件/选项的最后确认；页面仍可独立使用 |
| 提交、删除、改掌握状态等个人数据写入 | 可以对话中引导，但最终必须由显式确认控件触发 | 复杂时跳前台确认 | 每次写操作均做本人授权、CSRF/请求校验、幂等和结果回读；失败不假报成功 |

矩阵是路由原则，不代表所有能力已实现。每条学生前台流程应登记当前承接等级：`助手可直接完成`、`助手引导后跳转`、`仅前台`，避免产品描述超出现实能力。

## 工作流契约与上下文传递

为每个支持的流程建立一个可审计的能力登记（可先用 Python 配置/明确的路由映射，不要求立即开发通用工作流引擎），至少包含：

- `workflow_id` 与用户能说出的意图/别名；
- 必需上下文（例如来源类型、本人错题记录 ID、题库题 ID、小问、学科）；
- 适用范围和禁用条件（例如仅英语可生成变式）；
- 承接模式（助手内查询、助手内确认执行、准备上下文后跳页面）；
- 实际调用的共享 service/API、权限检查和副作用级别；
- 前台目标 route 与允许传递的结构化状态；
- 所需确认步骤，以及完成/失败后如何回读状态。

上下文传递策略：

1. **普通链接维持现状，流程动作单独建模**：普通 Markdown 链接/题目资源仍新标签打开；只有明确标记为“前台工作流”的结构化动作，才允许用户点选后在当前标签导航。不要全局改变助手对所有链接的打开策略。
2. **同标签页跳转优先**：流程动作目标必须来自服务端生成/白名单验证的站内路径，不能采用模型自由拼接的 URL；助手对话可按现有 session 机制恢复，但目标页仍须重新检查题目权限。
3. **用户明确选择新标签时**：使用绑定学生身份、短时有效、单次或窄范围的 server-side workflow state/token；新页读取后再授权校验。不要把答案、整段聊天、认证信息写进 URL，也不要信任 query 里的 user/student ID。
4. **只传最小业务状态**：以经授权的 `question_url`/记录 ID 为定位输入；辅助标签只是显示上下文，不作为授权。只传来源、已确认筛选值、流程阶段等结构化状态，每项都需服务端白名单校验。缺状态、过期或权限改变时，安全回退并提示。
5. **前台和助手使用同一个 service**：助手 tool 只做意图/参数解析和调用适配；不能复制题库排序、学科门槛、限流、写入或所有权规则。
6. **结构化动作安全渲染**：若聊天响应需要按钮，使用服务端构造的有限动作 schema（动作类型、显示文字、允许的站内目标/业务 ID），由前端 DOM API/`textContent` 渲染；不把模型输出当 HTML，也不接受模型任意 URL。
   - 当前 P1 同页导航动作仅由已完成的只读工具 trace 派生，作为 `/assistant/chat` 的学生专属可选 `actions` 字段返回；模型回复正文里的 URL 仍走普通新标签 Markdown 链接。
   - 每个动作仅含 `type=navigate`、服务端生成的 `href`、短 `label` 和可选最小题目 `context`；目标受学生页面 path/query allowlist 约束。前端再做一次同源/path 校验，点击才执行同标签导航。

### 错题来源适配约束

- 统一错题 `record_id` 不是统一题目 ID：bank/school 是本人复习记录 ID，homework/manual 是对应题目 ID。每个查询端点都必须先按 `source_type + record_id` 运行现有 `item_exists` / `selected_cards` 授权，再计算相似题或调用模型；不可跨来源解释同一个数字 ID。
- 现有 `student_bank.similar_questions()` 要求原始题库树结构和 paper，不可把统一卡片硬拼成该结构。保留旧签名供题库/校内路由继续使用；新增 adapter 接受已授权卡片的 `subject`、`target_parts`、`target_tags`、`target_stem` 等，产出相似服务输入。
- bank 英语保留按已选小问叶子标签匹配；母题 `mother_context` 只作题干背景，不能向匹配标签或生成考点回退；homework/manual 等来源按已验证的目标考点匹配系统题库。候选排除源题时先区分来源命名空间，只有 bank 来源才能按 bank question ID 排除。
- school 输入只允许使用学生已发布/可见的考试快照；相似结果只查当前学生可见的系统题库，返回题号、题干、学科、试卷来源、匹配理由、策略版本和站内详情链接，不返回答案、解析或完整内部 bank `data`。
- 相似服务会归一化“高中/初中英语”，而当前变式 `supports_subject` 对 `英语` / `English` 的判定更严格。UI 与服务端必须共用一个受测学科归一化函数；其他非英语一律禁用/拒绝，且拒绝不占变式额度。
- 现有 `POST /student/wrong-question/<source_type>/<record_id>/variants` 已覆盖四类来源和授权/限额/模型配置；优先复用，不从 assistant 或详情路由复制生成/存储逻辑。一次生成会消耗额度并创建待保存记录，失败也可能消耗请求次数；显式确认文案要说明这是一次 AI 生成请求。

## 分期实施

### P0 — 助手与前台可连续接力（本轮英语闭环）

- 完成 [英语错题变式 UX 计划](english-wrong-question-variant-ux-plan-2026-12-13.md)中的同屏库内/库外双分支。
- 从错题详情给助手带入可验证的源题 ID、题源、英语学科、题号/小问和考点；不用只带一段自然语言题干。
- 助手支持两种意图：查库内相似题；生成英语库外变式题。未指定时先问“找题库已有题，还是生成新题”，不替用户默选。
- 助手结果以卡片显示`题库已有`或`AI 新生成`、考点和题目来源；相似题给“前台查看”动作，变式给“确认生成”“保存到个人练习”“打开个人练习”动作。
- 生成与保存调用现有服务端能力；非英语提示仅英语开放并提供库内相似题/前台帮助，API 始终拒绝非英语变式请求且不扣配额。
- 保留现有前台按钮、页面导航和完整手动流程；从助手跳前台后能回到同一题和对话。

**P0 验收**：同一题可从前台和助手分别启动；两种方式查询到一致的相似题，生成/保存的变式在前台个人练习中一致可见；学生未确认前不发起生成/保存；跳转后题目上下文不丢且重新校验权限；非英语在助手/UI/API 三层均不能生成。

### P1 — 扩展常用只读与引导式流程

- 盘点学生端高频入口（作业待办、提交状态、批改/成绩、错题、薄弱点、校内试卷、个人练习），为每个流程登记承接等级和入口。
- 优先扩展助手内只读查询、带链接的结果卡片、澄清问题和“在页面继续”按钮。
- 对复杂前台流程（选文件、填长答案、批量勾选、打印/组卷）先做上下文准备和明确跳转，不急于把整套页面重造为聊天。
- 在助手内加入服务端生成的前台快捷入口（如错题本、个人练习）及已授权当前错题的“回到前台继续”动作；从 `my_wrong_questions`、`my_similar_questions`、`search_my_library_questions`、`my_library_question` 的真实只读工具结果提取有限的“当前标签查看”按钮。工作流动作同标签导航，聊天正文中的普通 Markdown/题目资源链接仍保持新标签；只接受服务端 trace 中经路径白名单验证的目标，不将模型 Markdown URL 自动改为同页动作。
- 后续扩展成绩、作业等深链时逐项明确可传状态白名单；不一次性改写共享 Markdown link renderer。

### P2 — 经授权的助手内写操作

- 逐项选择低风险、可撤销、可幂等的个人写操作（例如保存变式、更新个人练习状态），提供结构化确认卡片和操作回执。
- 删除、提交成绩相关材料、改变影响进度的状态等高影响动作优先继续留在前台确认；在真实使用反馈、审计和撤销设计成熟前不自动化。
- 逐条增加可见的执行历史、撤销/更正路径、失败恢复，不给模型直接数据库写权限。

## 安全、测试与衡量

- **权限**：工具/服务端按当前登录学生重新鉴权，忽略模型给出的用户 ID；跨学生尝试、越权题目、过期状态必须拒绝。
- **副作用**：每个工具声明只读或写入；生成 AI 内容（调用配额/产生待保存记录）也算副作用，需确认；重复提交保证幂等或明确重复结果。
- **意图安全**：模糊意图先澄清；回答中生成的链接只能来自服务端允许的路由/真实查询结果，不能让模型拼造越权 URL。
- **E2E**：从学生首页助手入口与每个对应前台入口分别启动；查询、补问、确认、取消、前台跳转、返回恢复、写入回读都覆盖。特别测同源错题：库内相似题与英语库外变式可并列选、都可只执行一项、两项结果互不覆盖。
- **回归**：前台保留完整功能且不依赖助手 JS；助手未配置、断网、超时或权限不足时，前台仍可独立完成支持的操作。
- **指标**：按工作流统计助手独立完成率、助手→前台接力完成率、前台单独完成率、澄清/取消/失败率、上下文恢复成功率、越权拦截数和用户改走前台比例。目标是扩大可承接范围，不以降低前台使用量为成功标准。

### 定向测试顺序（集成后串行）

1. 题库相似规则、学生详情/权限：`pytest -q tests/test_student_bank.py tests/test_student_review_assistant.py`
2. 学生上下文与助手只读工具：`pytest -q tests/test_student_discussion_context.py tests/test_assistant_tools.py`
3. 多来源变式、练习路由与保存：`pytest -q tests/test_student_manual_questions.py tests/test_practice_routes.py tests/test_student_practice.py`
4. 校内题源和选中小问：`pytest -q tests/test_student_school_exams.py tests/test_student_selected_part_prompts.py`
5. 服务端结构化导航动作：`pytest -q tests/test_student_assistant_workflow_actions.py`
6. `/assistant/chat` 多角色响应与操作日志回归：`pytest -q tests/test_student_activity_logs.py tests/test_assistant_tools.py`
7. 生成选项与目标标签校验：`pytest -q tests/test_student_variant_options.py tests/test_student_manual_questions.py tests/test_student_selected_part_prompts.py`
8. 助手 JS 的结构化动作/变式按钮和选项同步需新增隔离浏览器定向测试：仅绑定英语错题时显示；无题目/非英语时不显示可执行按钮；先显式确认再命中现有变式 URL；逐题保存到现有个人题库；teacher/admin 外观和链接不变。不与 pytest 或 7000 端口服务并发。
9. 上述集合一个进程依次完成、记录结果后，协调者再决定是否运行完整测试套件；各 Luna 子进程不等待、不重跑全局测试。

先以英语错题闭环验证双入口和接力契约；随后依据学生端使用频率扩展，不做一次性“大助手重构”。

## 实施拆分、并发边界与测试调度

按可验收的纵向切片推进；**并行只用于文件所有权互斥的工作包**，不为了并发而并发。第一轮使用 `GPT-6 Luna` 做只读代码审查与接口核对；接口契约冻结后再分派实现。

| 阶段/工作包 | 内容与交付 | 文件所有权（暂定，开工前确认） | 可并发关系 |
|---|---|---|---|
| 0. 基线与契约 | 盘点当前入口/权限/服务/API，锁定来源数据形状、响应 schema、学科门槛、失败语义 | 协调者读写本计划；审查子进程只读，不改文件、不跑测试 | 两个只读审查可并行；不运行服务/测试 |
| 1A. 库内相似查询 | 对银行、校内、作业、自主题源提供统一只读检索；银行英语题沿用小问级规则，其他题源用已授权卡片的目标小问/考点适配；限制返回学生可见题目且只回白名单字段 | 相似题 service owner 独占新增 `utilities/student_wrong_question_similarity.py` 及其 service test；详情路由 owner 独占 `student_wrong_question_routes.py` 和新 endpoint test。优先保留 `utilities/student_bank.py` 现有签名 | 可与 1B 并行；不得另一个进程编辑这些文件 |
| 1B. 错题详情双分支 | 同一详情展示库内/库外两面板、独立结果状态、来源/AI 标签、英语禁用态；不删现有入口 | 前端 owner：独占 `templates/student_wrong_question_detail.html`、`static/student_wrong_question_detail.js` 及必要的新样式文件；按冻结的 1A API 契约实现 | 与 1A 并行；只消费契约，不临时改后端 schema |
| 2A. 助手内英语变式（隔离切片） | 从已授权错题详情带入现有 variants/save 同源 URL；助手内显式确认后生成并显示结果卡片、逐题保存。复用现有学生 API，不新增助手工具 | 助手 UI owner 独占 `static/assistant.js`、`templates/_assistant.html`；详情模板 owner 独占 `templates/student_wrong_question_detail.html`，仅传服务端生成的同源 URL；样式协调者独占 `static/assistant_workflows.css` 和 `templates/base.html` 学生条件引用 | 两个助手 owner 可并行；不改 `app.py`、`utilities/assistant.py`、`student_variant_routes.py` 或 MCP 工具；测试统一后跑 |
| 2B. 助手通用接力 | 从可信只读 trace 生成服务端导航 action（题库相似题、库内定位、学生作业），前端以结构化按钮同标签跳转并恢复必要题目上下文；普通 Markdown URL 仍新标签 | 后端 owner 独占 `app.py`、新 `utilities/student_assistant_workflow_actions.py`、新 action test；前端 owner 独占 `static/assistant.js` | action schema 冻结后并行；不改 `utilities/assistant.py`/MCP、不改 Markdown link renderer；测试统一后跑 |
| 3. 练习接力 | 个人练习默认先做后看；选择题可输入选项字母、填空/翻译可输入文字；提交后展开参考答案供自我核对；仅在前端会话记完成状态，不回写错题/成绩/薄弱点 | UI owner 独占 `templates/student_variant_bank.html` 和专属 CSS；交互 owner 独占新 `static/student_variant_practice.js`；沿用现有只读列表 route，不改 variants/save API | 模板/CSS 与 JS 按冻结 DOM contract 并行；不碰 assistant/common route；测试在集成后串行 |
| 4A. 变式生成设置服务 | 变式 API 支持混合/指定题型、难度和数量；默认值兼容旧调用；设置非法时不消耗生成额度；Prompt 严格验证题型与数量 | 后端 owner 独占 `utilities/variant_service.py`、`student_variant_routes.py`、`prompts/student/variants/english_v2.md`、独立 service test | 可与 4B/4C 并行；先冻结 JSON 参数；不改共享 MCP/assistant server |
| 4B. 前台生成设置 | 错题详情可选混合/语法/选词/完形/阅读/中译英、难度、数量；显示将生成题数和额度确认，使用现有接口 | UI owner 独占错题详情 template/JS/CSS；按冻结 API 参数实现 | 与 4A 并行；不改 route/service |
| 4C. 助手生成设置 | 助手同样可选题型/难度/数量，确认后调用现有英语变式 API；逐题保存不变 | UI owner 独占 `_assistant.html`、`assistant.js`、workflow CSS；按冻结 API 参数实现 | 与 4A/4B 并行；不改 `app.py`、`utilities/assistant.py` 或 MCP |
| 4D. 批量保存与练习入口 | 错题详情与助手结果可一键保存全部未保存变式；串行调用现有逐题保存 API，逐题显示进度/失败；成功后直达个人练习 | 前台 owner 独占详情模板/JS；助手 owner 独占 `_assistant.html`/`assistant.js`；不改后端 | 两个 UI 工作包互斥并行；内部写请求必须串行，不新增批量 API |
| 5A. 校内试卷接力 | `my_course_papers` 结果提供服务端校验的“打开该课程校内试卷”同标签动作；课程过滤只来自本人只读工具结果，不接受模型拼接 URL | 后端 owner 独占 workflow action helper/test；前端 owner 独占 `static/assistant.js` | 固定 `/student/bank/school?course=<本人课程 ID>` 契约后并行；不改 `assistant.py`/MCP |
| 5B. 未交作业接力 | `my_pending` 结果提供未提交作业的同标签动作；服务端按当前学生、课程、作业名重新解析，只有唯一且仍未提交的匹配才生成签名链接 | 后端 owner 独占 `app.py` pending resolver、workflow action helper/test；前端沿用现有 `/student/lecture/<签名>` allowlist | 不改 `utilities/assistant.py`/MCP；测试串行，歧义匹配不生成动作 |
| 5C. 已发布批改接力 | `my_report` 仅在结果明确已发布时提供作业页动作；按当前学生重新核验唯一匹配的最新已发布提交后签名链接 | 后端 owner 独占 `app.py` report resolver、workflow action helper/test；前端沿用作业页 allowlist | 未发布、歧义或权限失效时不生成动作；不改 `assistant.py`/MCP |
| 5D. 我的课程入口接力 | `my_courses` 有有效本人课程结果时提供固定 `/student#student-homework` 动作；前端仅允许该精确路径/片段并清除旧题上下文 | workflow action helper/test + `app.py` role-gate 集成测试；前端 `static/assistant.js` allowlist | 不携带课程 ID、不接受模型 URL；目标是学生自己的课程作业区 |
| 5E. 薄弱点快捷入口 | 学生助手快捷链接可直达本人薄弱点页；保留现有错题本/个人练习入口，只在学生角色模板块显示 | `templates/_assistant.html` + 学生页渲染测试 | 纯前台只读导航，不改模型工具或共享 Markdown 链接行为 |
| 5. 扩展 | 按高频程度为作业、成绩、校内试卷等登记承接等级，逐项上线只读问答、接力跳转，再评估低风险写操作 | 每个工作流一个 owner/文件清单；共享 assistant 入口由协调者集成 | 并行只在不同 workflow adapter 与测试文件之间；公共 assistant core 单点集成 |

### 阶段 3 前端练习 DOM 契约

- 页面根：`[data-variant-practice-library][data-student-id]`。
- 每题卡：`[data-variant-practice-card][data-variant-id]`；作答输入 `textarea[data-variant-answer]`；控件 `button[data-variant-submit]` / `button[data-variant-retry]`。
- 显示状态 ` [data-variant-status]` / `[data-variant-feedback]`；参考答案容器 `details[data-variant-reference][hidden]`，只有学生提交非空作答后才展开。
- 交互 JS 只保存 per-student/per-variant 的 `completed` 标记到 `sessionStorage`，不保存答案文本；不发网络请求、不自动评分、不修改任何后端状态。
- 模板/CSS owner 与 JS owner 仅按此 DOM 契约并行；若需改命名，先协调后改，测试由主进程统一串行执行。

### 阶段 1A/1B 冻结接口契约

- 页面只向自身同源 endpoint 请求，不传题干/标签/学科作为可信输入：`GET /student/wrong-question/<source_type>/<record_id>/similar`。
- endpoint 先用现有 `item_exists`、`selected_cards` 按已登录学生和来源解析记录；不存在、非本人、未发布/不可见均 404。禁止只按裸 `record_id` 查候选或调用助手模型。
- 成功响应固定为 `{ok: true, policy: {version, granularity}, matches: [...]}`；每条 `matches` 仅含 `{question_no, part_no, granularity, stem, subject, material, year, exam_type, reasons, url}`。不返回 answer、solution、score/debug、完整题库 `data`、候选内部 ID。
- 无匹配以 200 + `matches: []` 返回；前端能与加载中/失败分辨。服务端统一构造真实题库详情站内链接。
- bank source 在验证后解析系统题/已选小问，尽量调用现有英语小问匹配规则；其他来源只用已授权卡片的目标学科/已选叶题/规范考点在系统题库中匹配。`mother_context` 只作背景。跨来源同号不互相排除。
- 前端 UI 只依赖此 schema 和现有变式 API；schema 确认后，1A 与 1B 可分别开发。若实现发现契约不够，先由协调者更新契约，再继续，不由两个工作包各自更改。

### 阶段 4A/4B/4C 冻结变式设置契约

- 现有 POST route 接受可选 JSON `{question_type, difficulty, count}`；缺省兼容当前行为：`mixed`, `similar`, `3`。
- `question_type` allowlist：`mixed`, `grammar`, `word_bank`, `cloze`, `reading`, `zh_to_en`；指定具体类型时服务端校验每道返回题均符合所选类型。`mixed` 允许模型按目标考点选择题型。
- `difficulty` allowlist：`easier`, `similar`, `harder`，只影响提示要求，不宣称自动测定客观难度。`count` 是 1–5 的整数；布尔、浮点、字符串或越界值返回 400。
- 所有设置先由服务端验证，错误请求不得占生成额度；合法请求仍按“每来源记录每小时/每天一次生成请求”计额，无论题数是多少；后端模型失败可能消耗一次请求，UI 生成确认须明确提示。
- 结果继续返回 `{ok,variants,count}`，保持每题 `id/title/question_type/tested_concepts/stem/answer/solution/model/generated_at` 格式；保存 API 不变。Assistant 与错题详情必须送相同 JSON 设置，不各自复制验证规则。

### 并发和冲突控制

- 每个并行进程启动前声明：目标、模型 `hai-openai/gpt-6-luna`、可改文件白名单、禁止改文件、测试范围。若两项任务必须编辑同一文件，改为顺序执行，不依赖最后再解决冲突。
- 子 agent 是独立上下文，不能假设它会看到另一个 agent 尚未交付的改动或收到对方的消息。并行任务必须靠启动时给出的完整契约独立完成；任何需要读取/修改对方进行中的文件的集成步骤，由主进程在 agent 完成后串行处理。
- 工作树当前有其他未提交/未跟踪修改。实现前保留这些修改；子进程不得清理、重置或覆盖。优先给代码工作包使用独立 worktree；若某依赖未提交改动而无法移植，则留在当前树按互斥文件清单协作。
- 只读审查阶段不运行测试。实现时每个 owner 只运行自己的**单文件/小集合定向测试**，且测试使用项目临时数据库/fixture，不连接 `data.sqlite` 或运行中的 7000 端口实例。
- 不让并行进程各自等待/重跑全局 `pytest`。合并所有工作包后由协调者**串行**运行一次相关集成测试；无失败且工作区安静后，再串行运行一次约定的完整测试集。全局测试期间不启动第二个 pytest、浏览器 E2E 或会争用 SQLite/端口的服务。
- 集成以 API/schema 和目标文件清单为边界；先合并后端契约，再接 UI/助手。提交测试结果、实际命令和失败范围；失败后只重跑受影响的定向集合，禁止 agent 自动扩大到全量套件。
- 助手导航策略仅作用于结构化学生流程动作，不改共享 Markdown link renderer 的默认新标签行为；修改 `templates/_assistant.html` 前先确认确有需要，因为它是 admin/teacher/student 共用模板。
- 不在 `utilities/assistant.py` 盲加写工具：该工具表也被 MCP 使用。助手内写操作优先放在学生专属、已鉴权/CSRF 的流程控制器中，共用底层 service；若确需改 `/assistant/chat`/`app.py`，先做多角色/MCP 影响审查。

### 每阶段停靠点

1. **契约评审**：确认题源/学科范围、权限、API schema、助手动作确认和跳转恢复方式；未确认不并行写同一依赖。
2. **工作包验收**：代码 owner 自检与定向测试；前台 owner 确认旧入口独立可用；助手 owner 确认只在显式动作下发生副作用。
3. **集成验收**：逐项演示“前台进入”“助手直接互动”“助手跳转并返回”三条入口，核对状态一致、英语门槛有效、失败可恢复。
4. **回归放行**：协调者串行集成测试、全量测试与必要的浏览器流程；发现问题先定位到单个工作包，再定向修复。

### 当前执行状态（2026-12-13）

- 阶段 0（两路 `GPT-6 Luna` 只读审查、来源/权限审查、响应 schema 冻结）：完成。
- 阶段 1A（相似题 endpoint/service/定向测试）与 1B（详情页双分支 UI）已由两个 `GPT-6 Luna` 实现进程并发完成，严格使用互斥文件白名单；详情页已按 endpoint 契约接线，英语别名也统一规范化。
- 测试环境已恢复：依用户要求，requirements-dev 通过清华 PyPI 镜像安装到本地 Python 3.12 用户级目录 `/Users/I064388/.local/lib/python3.12/site-packages`；另建 `/private/var/folders/ms/hth0clgn7m3fjszhn71m7t600000gn/T/opencode/gradeology-test-env-312-shared`（`--system-site-packages`）并验证可继承 Flask/pytest。项目 `.venv/bin/python` 实际运行 Python 3.12 且定向测试通过，但其 `pyvenv.cfg` 仍记载 3.9.6；未重建/覆盖这个既有 venv。没有使用 `--break-system-packages`，仓库依赖文件未改。
- Homebrew 在机器上不可用（PATH 与标准安装路径均未发现）；本次 Python 依赖都有 wheel，未为测试额外安装系统级 Homebrew。
- 使用项目 `.venv/bin/python` 串行复验定向测试通过：相似题 API 3 passed；题库/错题详情集 33 passed；学生讨论/助手工具集 63 passed、16 subtests；手动错题/变式/练习集 19 passed（添加助手桥接断言后该文件复跑 7 passed）；校内/小问集 26 passed。
- 阶段 2B 结构化动作 helper 与 `/assistant/chat` 集成后新增回归串行通过：`test_student_assistant_workflow_actions.py` + `test_student_activity_logs.py` 共 12 passed；学生路由动作来自白名单只读 trace，教师/管理员不返回 actions。
- 受影响 Python 文件 `py_compile`、前端 JS `node --check`、目标文件 `git diff --check` 和 4/4 助手桥接属性检查通过。阶段 5E 完成后串行全量测试 `./.venv/bin/python -m pytest -q`：1612 passed、172 subtests passed；无外部 AI 的隔离浏览器 E2E 已验证课程作业跳转，390×844 视口下首页、错题详情/助手、练习库无水平溢出。真实模型质量/生产环境验收仍未运行，发布验收仍暂缓。
- 当前工作树包含其他未提交改动，不创建不含这些基线改动的隔离 worktree；本轮只在同一树中并行修改互不重叠的文件。集成后由协调者串行执行上节定向测试，再决定是否跑全量测试。
- 阶段 2A 助手内变式已完成隔离实现：详情 4 个触发器都传递经服务端生成的同源 variants/save/practice 路由；助手只对规范化后的英语错题上下文显示生成按钮，用户确认后调用现有 endpoint，结果在面板中展示并逐题保存。未保存结果离开/切换题目前会提示；非英语解释限制。没有改 `app.py`、`utilities/assistant.py`、MCP 或变式后端。
- 2A 静态检查及相关定向 Python 测试通过；之后已用隔离合成环境覆盖错题入口、助手生成/保存和练习揭示，真实模型质量仍未浏览器验收。
- 阶段 2B 已完成结构化接力切片：服务端从白名单只读 trace 生成同标签导航 actions（作业、错题、相似题/库内题及本人课程的校内试卷筛选），前端二次校验后用 `textContent` 渲染按钮；题目上下文最小化恢复，普通 Markdown 链接仍新标签。未修改 `utilities/assistant.py`/MCP 工具。服务端 action 单测和 `/assistant/chat` 角色回归通过；隔离 E2E 验证了未交作业与已发布批改的动作和签名跳转。通用 workflow registry、跨标签状态票据及其它流程未实现。
- 阶段 3 个人练习接力已实现：个人练习题库默认隐藏答案/解析；输入选项或文字后才可提交并展开参考答案；完成标记按学生/变式 ID 存 `sessionStorage`，不保存原始作答、不自动评分、不写回错题/成绩/薄弱点。来源记录字段已纳入列表查询，仍可访问时提供回到原错题的链接，失效时明确提示。
- 阶段 3 的渲染/路由回归 `test_student_manual_questions.py`：7 passed；隔离浏览器验证确认答案先隐藏、提交非空作答后揭示，完成状态不回写服务端。
- 阶段 4A/4B/4C 均已完成：后端参数/Prompt、错题详情设置控件、助手设置控件共用 `mixed/similar/3` 默认及题型/难度/数量契约；非法设置在额度预留前拒绝，指定题型结果逐题校验。
- 阶段 4D 批量保存已完成：详情页与助手都可一键顺序保存未保存变式，保留单题保存/失败重试，全部成功后提供个人练习入口；多题请求不并发写 SQLite，重新生成时旧题目结果保留。
- 阶段 4 定向集合 `test_student_variant_options.py`、`test_student_manual_questions.py`、`test_student_selected_part_prompts.py`、`test_student_assistant_workflow_actions.py`、`test_student_activity_logs.py`、`test_practice_routes.py`、`test_student_practice.py` 串行通过：44 passed；阶段 5E 完成后全量测试通过：1612 passed、172 subtests passed。无外部 AI 的隔离浏览器 E2E 已完成，真实模型质量/生产环境验收尚未运行。
- 阶段 5A 已实现：`my_course_papers` 只为本人课程生成白名单 `/student/bank/school?course=<本人课程 ID>` action，重复/未知 query 拒绝；助手前端在当前标签打开并清理旧题目上下文。`test_student_assistant_workflow_actions.py` + `/assistant/chat` 角色回归 `test_student_activity_logs.py` 串行通过：13 passed。
- 阶段 5B 已实现：`my_pending` 只读结果按当前学生重新解析到仍未提交的唯一课程作业，再由 `url_for` 签名；重复/歧义、已提交或外部链接不会生成动作。前端允许普通签名作业页同标签跳转。action helper + `/assistant/chat` 集成测试串行通过：15 passed；JS 语法与工作流目标路由运行时检查通过。
- 阶段 5C 已实现：仅从已发布的 `my_report` 结果生成回到课程作业页的动作；服务端重新校验学生、课程、作业和最新已发布提交。现有测试覆盖未发布、过期和歧义匹配时拒绝跳转。
- 阶段 5D 已实现：`my_courses` 只读结果提供固定 `/student#student-homework` 同标签入口，点击时清除旧题目上下文；helper 与角色门禁回归共 19 passed，前端精确路由 allowlist 运行时检查通过。浏览器验证动作进入本人课程作业区。
- 阶段 5E 已实现：学生助手增加直达本人薄弱点页的快捷入口，不扩展 AI 工具或写操作；`test_student_activity_logs.py` + `test_assistant_tools.py` 串行通过：67 passed、16 subtests passed；全量测试通过 1612 passed、172 subtests passed。
- 阶段 5B/5C 动作边界回归 `test_student_assistant_workflow_actions.py` + `test_student_activity_logs.py` 串行通过：21 passed，覆盖重复名称、提交状态过期、最新报告未发布及未授权角色。
- 助手/变式闭环无外部 AI 的隔离浏览器 E2E 已完成：`/private/var/folders/ms/hth0clgn7m3fjszhn71m7t600000gn/T/opencode/gradeology-assistant-e2e-8tfs2pue/handoff.md` 与 `manifest.json` 记录合成环境、零外部 AI 调用、课程作业跳转、桌面/390px 流程结果及截图；既有 5001 服务及仓库默认数据库未访问。

## 学生主入口扩展与当前能力清单（2026-12-14）

本节把“学生登录后以 Digital Assistant 为主入口”的新增目标从原英语变式接力计划中拆出。前台页面仍保留为等价入口；助手负责自然语言澄清、可信数据查询、显式确认和页面接力，不成为绕过权限的通用写数据库代理。

### 学生端目前已开放的能力

| 学习任务 | 当前系统能力 / 数据边界 | 原入口与服务 |
|---|---|---|
| 课程与作业 | 查看本人选课、未交/逾期任务、提交状态；上传作业后查看教师已发布批改、逐题判定与报告。未发布结果对学生不可见 | 我的学习、讲次页、`/student/lecture/...` |
| 系统题库与校内试卷 | 浏览/搜索系统题库；查看本人已加入课程可见的校内考试快照；按母题/小问主动收录。主动收录不生成成绩或“做错”判定 | 题库、校内考试页、bank/school student services |
| 统一错题本 | 作业错/半对、系统题库收录、校内试卷收录、自主录题四种来源；按学科/来源/掌握状态/标签筛选；补录作答与错因、图片订正、移出、组卷、复习状态 | 错题本、`student_wrong_question_routes.py`、`student_wrong_question_state.py` |
| 图片自主录题 | 选本人已加入课程，上传一道 PNG/JPG/WEBP 或 PDF；OCR 识别题干、生成未核验参考答案并尝试匹配课程知识图谱。服务端限频、按本人授权、失败不会留下错题记录 | 错题本上传窗、`POST /student/manual-wrong-question/upload` |
| 薄弱点与针对练习 | 个人薄弱点图谱、按知识点状态/前置关系排序、查看相关错题、开始针对性练习；教师判定与个人自主录题分开展示 | 薄弱点图谱、practice session API |
| 专属练习题库 | 保存英语 AI 变式；先作答再看参考答案；可提交个人练习并查看 AI 反馈，AI 练习不会写入教师成绩/正式错题；个人错因需学生确认 | 我的专属题库、practice attempt/error services |
| 个人/系统记忆卡片 | 系统卡按权限只读；个人卡片可复习、按间隔评分、建组/编辑/删除；错题可先查系统卡覆盖，再生成可编辑缺口建议，只有显式采用才写入个人卡组 | 我的专属卡片、`student_card_suggestion_routes.py`、flashcard scheduler |
| 学习助手（已有） | 本人课程/作业/报告、错题与相似题、库内题搜索/读取；错题详情可带题讨论；英语错题的变式生成/保存已可在助手上下文中完成。普通 Markdown 链接与结构化前台跳转仍分开处理 | `templates/_assistant.html`、`static/assistant.js`、`utilities/assistant.py` |

### 本轮新增承接

| 承接切片 | Digital Assistant 表现 | 安全与复用约束 | 状态 |
|---|---|---|---|
| 学生主入口 | 我的学习页顶部明确展示 Digital Assistant，并可直接打开；全局浮窗仍保留 | 不替换错题本/课程/卡片等前台流程 | implemented |
| 图片错题录入 | 助手内拖入/选图、选本人课程、附上自然语言描述；单次确认后复用既有 OCR 入库端点，成功后建立已授权错题上下文并可继续聊天 | 图像只发给现有 OCR 上传服务，不作为 `/assistant/chat` 的任意多模态消息；描述作为本人不确定回忆/错因笔记，AI 参考答案标未核验；失败保留草稿 | implemented |
| 长叙述与多轮 | 聊天文本上限调整为单条 8,000 字；结构化错题上下文下允许较长的解题过程追问；超限拒绝而非静默截断 | 仍由平台/学科范围规则过滤，普通无关闲聊不开放 | implemented |
| 单学科薄弱分析 | 动态读取学生可见学科；增加只读 `my_weak_points(subject)`；回答包括个人已有计数、复习状态与样本边界 | 按登录学生/已选课程过滤；自主录题作为个人线索，不伪装为教师判错；不凭少量标签断言根因 | implemented |
| 勾选错题后继续 | 错题查询返回可勾选记录；勾选 ID 在服务端按来源重新授权后才放入模型上下文；可批量改“学习中/已掌握” | 选择项由白名单工具 trace 产生；状态写入复用现有原子 batch endpoint、CSRF 与答案记录检查，每次变更再确认 | implemented |
| 整理个人记忆卡 | 当前错题上下文可打开“是否需要整理成专属记忆卡”；沿用查重 stage token → 生成缺口候选 → 编辑 → 显式采用现有 API | 每次 AI 查重/生成均先确认；采纳按钮再确认；系统卡只读，个人卡才写入 | implemented |

### 后续按纵向闭环推进

1. **P0（本轮）**：学生主入口、拖拽图片 + 描述录题、可信错题选择、单科薄弱分析、错题到个人记忆卡的复用闭环。
2. **P1**：在助手里增加“来源/学科/时间/复习状态”逐步澄清器；把助手选择的错题集合转交到错题本/组卷页时保留经服务端校验的最小筛选状态，不在 URL 放聊天全文或自由 ID。
3. **P2**：作业文件提交、校内卷多选、订正图片/长答案、个人卡片逐张复习等复杂页面继续做助手准备上下文 + 前台接力；只有独立通过确认/撤销与权限测试后才加写操作。
4. **P3**：真实浏览器验证桌面/窄屏拖放、键盘可达、失败重试、跨来源勾选和记忆卡 staged flow；真实 AI 与生产部署验收需要单独授权，本轮不触发真实模型。

### 本轮回归

- 定向集合：`tests/test_student_digital_assistant.py`、`tests/test_student_assistant_workflow_actions.py`、`tests/test_assistant_tools.py`、`tests/test_student_manual_questions.py`、`tests/test_student_activity_logs.py`、`tests/test_student_review_assistant.py`。
- 所有上传/OCR/聊天相关测试使用合成文件与 mock；没有访问默认 `data.sqlite`、运行中的端口或外部 AI。
- 集成后全量回归 `./.venv/bin/python -m pytest -q`：**1910 passed、172 subtests passed**；唯一 warning 是既有 zip fixture 重复 `exam.tex` 名称，测试通过。
- 本轮保持当前工作树中原有未提交更改；不重置/覆盖与本功能无关的页面和资料。
