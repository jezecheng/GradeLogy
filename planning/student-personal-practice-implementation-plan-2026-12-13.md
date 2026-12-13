# 学生端专属题库与记忆卡实施计划

> 配套设计：[学生端专属题库、错题卡片与个人知识卡设计](student-personal-practice-and-flashcard-design-2026-12-13.md)
>
> 总体拆分：**9 个阶段（Phase 0–8），29 个切片**。每阶段集成验收后只提交一次；不按单个切片逐次提交。
>
> AI 约束：Phase 0–7 仅用离线 mock/stub 验证；真实 API、模型质量和费用审计只在用户指定的 7000 端口环境统一 UI 审计时开展。未经该阶段单独确认，不连接生产/在线环境。

## 1. 执行规则

1. **Phase 0 已完成方案冻结**；Phase 1 开始实现导航与入口文案，之后按依赖顺序前进。涉及接口/状态含义时先冻结契约，再并行写不同文件。
2. **每阶段一次提交**：所有切片集成、定向测试通过、变更范围检查完成后，由协调者按该阶段文件清单显式暂存并提交一个 commit；不暂存其他工作区内容。
3. **并行以文件互斥为硬条件**：启动工作包时明确使用完整模型名 **GPT-6 Luna**、目标、可写文件、禁止文件、测试责任。一个文件同一时间只有一个 owner。后端/API 契约未冻结、或依赖对方未提交工作时，不启动 UI 并行包。
4. 子代理只做其声明文件范围内工作，不运行全量测试、不启动共享服务；合并/集成后的定向测试由协调者单进程串行执行。
5. 当前工作树已有多项与本计划无关的未提交/未跟踪工作。保留其内容；阶段提交仅包含下表明确列出的实现文件和本计划规定的新测试。
6. **减少全量测试**：每阶段先跑变更相关的定向集合；Phase 1–6 不逐阶段跑全量。Phase 7 完成时串行跑一次全量基线；Phase 8 在线审计执行其专属小集合和 UI 检查，不重复全量，除非发现公共基础代码回归。
7. Phase 4 的 AI grader 所有测试通过 stub/mock，无外部请求；阶段中间件、答案内容和测试 fixture 不使用真实学生数据。
8. Phase 8 的 7000 真实 API/在线审计必须确认隔离/测试账号、模型配置和一次调用费用上限；本计划不授权提前连接，也不将真实 Key 写入代码、文档或截图。

## 2. 阶段与切片总览

| 阶段 | 切片数 | 目标 | 阶段提交门槛 |
|---|---:|---|---|
| 0. 设计与契约 | 1 | 完成产品边界、导航映射、数据与 AI 反馈设计、验收和参考依据 | 设计/执行计划入库；无业务代码变化 |
| 1. 导航与命名 | 3 | 按指定次序调整桌面导航，并统一题库/卡片/助手中的入口名称；保留薄弱点入口 | 角色、移动导航和路由渲染定向测试通过 |
| 2. 错题本翻卡 | 3 | 错题正面/背面展示；翻面直接显示当前学生可见的答案、解析/步骤，不触发 AI | 权限、空答案、未核验答案、键盘/触屏翻转测试通过 |
| 3. 专属题库筛选与关联 | 4 | 学科/题型/原题来源筛选与分页；同源题、相似系统题和已保存变式建立可解释关联 | 过滤契约、相似题权限和不自动复制的回归通过 |
| 4. 作答记录与 AI 批改 | 5 | 逐次保存个人作答；点击翻面后运行异步友好的结构化评分；有练习状态筛选、加载、失败、不确定、重试状态 | 模拟器覆盖 verdict/超时/重复请求；隐私、CSRF、限额测试通过 |
| 5. 错因事件与个人分析 | 4 | 错误成为可确认/驳回的个人练习候选；按学科、题型、考点和错因汇总 | 与老师成绩/官方错题隔离；小样本抑制与跨学生隔离通过 |
| 6. 错题抽取专属知识卡 | 4 | 复用现有查重/建议/采纳流程，为学生个人卡组增加错题血缘、学科与类别 | 系统订阅卡只读、个人卡归属、重复卡、来源失效回归通过 |
| 7. 掌握淡出与调度 | 3 | 为专属题库提供可逆的学习状态和到期维护；从主列表逐渐淡出但不删除 | 不同日期连续正确、错误回退、过期再现和全量测试通过 |
| 8. 在线统一 UI 审计 | 2 | 在未来指定 7000 环境审查真实 AI 延迟、质量、费用、移动 UI 与权限 | 获用户确认的隔离/账号/单次费用门槛；完成审计记录；之后评估是否发布 |

**总计：9 阶段、29 切片。** 计划的 Phase 8 只在用户指定 7000 环境准备好后开展；现在的实现启动从 Phase 1 开始。

## 3. 切片文件所有权与依赖

### Phase 0 — 设计与契约（已完成，1 切片）

| 切片 | 交付 | 文件 owner | 验收 |
|---|---|---|---|
| 0.1 设计/执行契约 | 设计原则、现状复用点、路由映射、数据边界、实施阶段和参考文献 | 协调者 | `student-personal-practice-and-flashcard-design-2026-12-13.md` 与本计划已创建；未改业务代码 |

**Phase 0 提交内容**：仅上述两个计划文档。

### Phase 1 — 导航与命名（3 切片，已实现）

**冻结名称与桌面顺序**：
`我的学习` → `校内试卷` → `校外题库` → `我的错题本` → `我的专属题库` → `我的专属卡片`；原“薄弱点”保留为之后的入口，不删除。

| 切片 | 交付 | 可写文件 | 禁止触碰/依赖 | 并行关系 |
|---|---|---|---|---|
| 1A 桌面/移动导航 | 桌面侧栏按冻结顺序与名称；移动栏保留 5 项容量，使用“学习/校内/校外/错题/专属题库”，其他入口仍在“更多”；endpoint 不变 | 协调者独占 `templates/_portal_nav.html` | 保留 `student_home.html` 现有未提交改版；不改 endpoint 或页面业务逻辑 | 与 1B、1C 文件互斥，可并行 |
| 1B 页面/助手名称一致 | 题库/校内试卷、专属题库、专属卡片及助手快捷链接统一显示名；仅改文案，不改内容/权限/API | GPT-6 Luna owner 独占 `templates/student_bank.html`、`templates/student_bank_paper.html`、`templates/student_bank_question.html`、`templates/student_school_exams.html`、`templates/system_bank.html`、`templates/student_variant_bank.html`、`templates/student_cards.html`、`templates/student_cards_import.html`、`templates/student_wrong_question_detail.html`、`templates/_assistant.html`、`templates/report.html`、`static/assistant.js`、`static/student_wrong_question_detail.js`、`static/student_card_suggestions.js`、`tests/test_page_errors.py` | 不改 `_portal_nav.html`、`student_home.html`、后端/API、通用 Markdown 链接行为；忽略纯操作语境下“加入/移出我的卡片”旧术语 | 与 1A、1C 并行；只做冻结的 label 替换 |
| 1C 导航回归 | 验证学生角色导航顺序、endpoint、更多菜单和关键页面标题；检查教师/管理员没有学生专属入口 | GPT-6 Luna owner 独占新 `tests/test_student_learning_navigation.py` | 不改模板/JS、其他测试文件 | 与 1A、1B 并行；只新增独立测试文件 |

Phase 1 定向测试：`tests/test_student_learning_navigation.py` 与 `tests/test_page_errors.py::TestStudentPages`；当前共 7 项通过。不跑全量；`tests/test_assistant_tools.py` 无对应导航/标签断言。

### Phase 2 — 错题本翻卡（3 切片，已实现）

| 切片 | 交付 | 可写文件 | 禁止触碰/依赖 | 并行关系 |
|---|---|---|---|---|
| 2A DOM/可见数据契约 | 冻结错题卡正反面、已有答案/解析、未核验标记与缺答案状态；只输出当前学生已授权内容，提供无 JS 原生 `<details>` 回退 | 协调者独占 `templates/student_wrong_questions.html`；DOM 契约为 `.wq-flip-card[data-wq-flip-card]`、`[data-wq-flip-front]`、`[data-wq-flip-back]`、`button[data-wq-flip-open]`（初始 `hidden`，含 `aria-controls`/`aria-expanded`）与 `button[data-wq-flip-close]`；背面只用现有 `q.answer`/`q.solution` | 不改来源授权/API、`student_wrong_question_routes.py` 或已有卡片交互脚本 | 已完成 DOM 冻结；随后可并行 |
| 2B 翻转交互/响应式 | 加载后启用翻面按钮；隐藏/显示两面、同步 `aria-expanded`、转移并还原焦点；原生 button 支持 Space/Enter/触屏；减少动态效果；无请求 | GPT-6 Luna owner 独占新增 `static/student_wrong_question_flashcards.js`、`static/student_wrong_question_flashcards.css` | 不改模板、其他 JS/CSS、错误数据服务；不得添加 fetch、AI 调用或掌握状态写入 | 依赖 2A DOM 契约；可与 2C 并行 |
| 2C 模板/交互回归 | 验证有/无答案、核验标记、背面默认隐藏、键盘/触屏原生按钮语义、当前学生数据隔离与翻卡脚本无网络请求 | GPT-6 Luna owner 独占新 `tests/test_student_wrong_question_flashcards.py` | 不改模板/JS/CSS/API，不运行服务或全量测试 | 依赖冻结 DOM；可与 2B 并行 |

Phase 2 定向测试：`tests/test_student_wrong_question_flashcards.py`、错题本列表渲染、学生数据隔离与答案展示回归共 9 项通过；翻卡 JS 语法检查通过。不跑全量测试，不触发 AI。

### Phase 3 — 专属题库筛选与关联（4 切片，已实现）

| 切片 | 交付 | 可写文件 | 禁止触碰/依赖 | 并行关系 |
|---|---|---|---|---|
| 3A 筛选查询契约 | `subject`（当前学生自己的精确学科值）、`question_type`（受控题型/`unknown`）、`source`（homework/bank/school/manual）、可选 `source_record_id` 深链、正整数 `page`；固定每页 20，按 `saved_at DESC,id DESC`，越界页夹到末页；所有查询 owner-scoped | GPT-6 Luna owner 独占 `student_variant_routes.py`、`utilities/student_wrong_question_variants.py` 与新过滤测试；模板 context 冻结为 `questions`、`subjects`、`question_type_options`、`source_options`、`filters`、`pagination` | 暂不加 mastery/status（尚无服务端 attempt）；不改 `utilities/assistant.py`/MCP、AI 生成逻辑 | 契约冻结后与 3B/3C 并行 |
| 3B 同源/相似关联服务 | `related_saved_variants(db, student_id, variant_id, make_url)` 仅返回当前学生且已保存的同源兄弟变式摘要；`related_system_questions(db, source_type, authorized_card, make_url)` 包装现有规则服务；响应不含答案，不自动保存 | GPT-6 Luna owner 独占新增 `utilities/student_variant_related.py` 及其 service test | 不改 route、模板/UI、AI 生成器；结果 owner-scoped | 输入/输出 schema 冻结后与 3A/3C 并行 |
| 3C 题库筛选 UI | 页面增加学科/题型/来源 GET 筛选、清除/分页/关联来源提示；卡片保留原题来源与筛选上下文 | GPT-6 Luna owner 独占 `templates/student_variant_bank.html` 与 `static/student_variant_bank.css` | 不改 routes、JS 和 3B service；不呈现伪造的练习状态 | 依赖 3A query/schema contract；与 3A/3B 并行 |
| 3D 关联 API 与交互 | 只读 owner-scoped `GET /student/practice-questions/<variant_id>/related`，JSON 为 `source_visible`、`related_variants`、`similar_questions`、`policy`；按钮显式加载同源变式/系统相似题，含空/失败态；只给链接，不复制题目 | 3C 完成后协调者独占 `student_variant_routes.py`、`templates/student_variant_bank.html` 和相关 CSS，冻结 DOM：`button[data-variant-related][data-related-url][aria-controls][aria-expanded]` + 初始 hidden `[data-related-panel]`；随后 GPT-6 Luna owner 独占 `static/student_variant_practice.js` 与新 route/UI test | API 对非本人/未保存题返回 404；响应不含 answer/solution，不调用 AI、不写入题库；不在页面加载时请求 | 依赖 3A/3B 合并及 3C 完成；DOM/API 冻结后 JS/test 可并行 |

**状态筛选依赖说明**：当前完成态仅在 `sessionStorage` 且不保存作答；Phase 3 不把它假装为跨设备掌握状态。Phase 4 的 attempt 表落地后，再将 attempt 状态作为个人练习筛选项接入。

Phase 3 定向测试：题库筛选/分页、同源关联脱敏、owner 权限/来源失效、既有生成与保存流程共 29 项通过；`static/student_variant_practice.js` Node 语法检查通过。不跑全量测试，不调用真实 AI。

### Phase 4 — 作答记录与 AI 批改（5 切片）

| 切片 | 交付 | 可写文件 | 禁止触碰/依赖 | 并行关系 |
|---|---|---|---|---|
| 4A attempt schema | 新增逐次作答、幂等键和 grader 状态迁移；多学生/多题外键和可删除策略 | 协调者独占 `db.py`/迁移 test | 不改 grader/UI；只新增字段/表，不重写旧变式存储 |
| 4B grader service | 确定性选项评分适配器和开放题严格 JSON grader contract；stub 可覆盖全部 verdict | GPT-6 Luna owner 独占新增 `utilities/student_practice_grader.py` 和 service test | 不改 DB/API/Prompt 其他目录；无外部网络调用 |
| 4C attempt API | POST 新 attempt、本人权限/CSRF/频率限制/幂等、background/operation 状态与回读 API | 协调者独占 `student_variant_routes.py` 与 route test | 不改 `utilities/assistant.py`/MCP 和前端模板 |
| 4D 卡片作答 UI | 输入/翻面提交、loading 动画、成功/不确定/失败状态实时更新、断网保留答案；在服务端 attempt 状态基础上增加“待练/学习中/暂时掌握”等练习筛选 | GPT-6 Luna owner 独占题库模板/`static/student_variant_practice.js`；不得与 Phase 3 同时写这些文件 | 只消费冻结 attempt schema；不得在 page load 调 grader |
| 4E 整体安全回归 | 答案不跨学生、未提交无请求、双击幂等、超时重试不丢答案、不改教师成绩 | GPT-6 Luna owner 独占新增 integration test | 不改业务代码；协调者合并后串行定向测试 |

### Phase 5 — 错因事件与个人汇总（4 切片）

1. 5A：定义错误类别和 confirmed/pending/dismissed 事件 schema，绑定 attempt 和 concept/source；独占错误 ledger service/测试。
2. 5B：确认/更正/驳回接口，始终 owner-scoped；错误事件不能写入教师判分；独占 route/test。
3. 5C：按学科/题型/概念/时间窗做本地统计，低样本标“数据不足”；不调用模型；独占 aggregation service/test。
4. 5D：页面汇总卡与点击回到相关题；独占 summary template/JS/CSS/test。

5A–5D 文件所有权在每阶段开始前逐项登记，禁止多个 owner 编辑同一共享文件；统计默认只用已确认个人练习错误，教师错题和学生主动收录单独展示。

### Phase 6 — 从错题创建个人知识卡（4 切片）

1. 6A：卡片 `category` + `source_type/source_id/part_key/source_hash` 血缘迁移，旧系统/个人卡数据不改坏。
2. 6B：扩展现有 `student_card_suggestion_routes.py` / `utilities/card_suggestions.py`，把错误候选转成学生可编辑建议；沿用两阶段查重 token、quota 和显式 adopt，不自动建卡。
3. 6C：卡片建议预览、学科/类别选择、来源回链和“加入我的专属卡片”按钮；系统卡继续只读。
4. 6D：去重、权限、归属、原错题失效、误删来源后仍保留已采纳卡片的回归测试。

同一阶段如服务文件与 UI 文件清单互斥，可使用 GPT-6 Luna 并行；迁移先合并并序列测试后，再集成 UI。

### Phase 7 — 掌握淡出与调度（3 切片）

1. 7A：复用 `utilities/flashcards.schedule` 并为题库 attempt state 加可回退的 spaced state；对旧题初始化为 new，不自动判掌握。
2. 7B：到期队列、学习中/暂时掌握/错误待确认/已掌握分区与“再练一次”；成熟卡折叠淡出而非删除。
3. 7C：模拟同日重复、跨日成功、lapse 回退、编辑题目 hash 变化、换学生/清历史和高负荷队列；阶段完成时跑一次全量测试并提交 Phase 7。

阈值先由配置/feature flag 控制，首批真实留存数据审阅后再校准；不在 Phase 7 自动写成绩或正式错题本。

### Phase 8 — 7000 真实 API / 统一 UI 审计（2 切片，延后）

1. 8A 预检：核实 7000 的代码版本、测试账号、数据隔离、模型配置和单次费用上限；无隔离/授权则停止。
2. 8B 在线 UI 审计：仅按用户届时批准的一次/有限次调用覆盖题型、答案标准、部分正确、不确定、长耗时/失败、保存与反馈；审计后记录可接受率、教师纠错率、延迟/费用、真实截图和回滚策略。

这两个切片现在标记为 **deferred / not authorized yet**；不因本轮文档或之前的 stub E2E 而预先触发在线调用。

## 4. 并行开发模板与每阶段提交规范

每个 GPT-6 Luna 并行工作包启动前必须提供以下内容：

```text
目标 / 冻结接口契约 / 可写文件白名单 / 明确禁止文件 / 是否允许测试 / 所属阶段切片 / 预期回报
模型全名：GPT-6 Luna（provider/model：hai-openai/gpt-6-luna）
```

- 并行建议只限：1A 与 1B/1C；2B 与 2C；Phase 3 在查询/关联/模板契约冻结后并行 3A、3B、3C，3D 的 route/DOM 集成必须等前三者完成；Phase 4 中 service、route、frontend 在 contract freeze 后的互斥文件包；Phase 5–6 每次只并行 service/UI/test 的不同文件 owner。
- 主协调者负责 `templates/_portal_nav.html`（该文件已有其他未提交改动）和阶段集成；任何 agent 不得重排/清理其他无关改动。
- 不允许 agent 启动全量 pytest、在线服务、真实模型或共享 DB。所有定向测试单进程执行；全量测试按上述门槛集中执行。
- 每阶段 commit 前：检查 `git diff --check`；明确 `git add` 文件清单；不暂存 `Papers/`、`outputs/` 或他人计划文件；阶段 commit message 以 `feat/fix/docs: ...` 命名。

## 5. 当前执行状态

- Phase 0 设计稿与本计划已在 `f312b1c` 提交。
- 本计划共 9 阶段、29 切片；Phase 1 导航与命名已提交（`205fa74`，7 项通过），Phase 2 只读错题翻卡已提交（`0826f64`，9 项通过）。Phase 3 的学科/题型/来源筛选与只读关联已实现，定向测试 29 项通过；协调者将在范围核对后一次性提交 Phase 3。之后进入 Phase 4 attempt 持久化，届时再加练习状态筛选与 mock AI 批改。
- 不安排 Phase 8 真实 API 调用，等用户将目标部署到 7000 端口并在统一在线 UI 审计时单独授权。
