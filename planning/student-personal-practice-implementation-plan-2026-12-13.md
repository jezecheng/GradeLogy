# 学生端专属题库、记忆卡与 LaTeX 组卷实施计划

> 配套设计：[学生端专属题库、错题卡片与个人知识卡设计](student-personal-practice-and-flashcard-design-2026-12-13.md)
> LaTeX / TeXPage 体验与 package 研究：[工作台与 PDF 服务方案](latex-workbench-and-pdf-service-research-2026-12-14.md)
>
> 总体拆分：Phase 0–8 已完成；新增 Phase 9–10 **两大实施阶段、14 个切片**。新工作只在 Phase 9、Phase 10 两个大型里程碑结束时提交，不按切片或小阶段提交。
>
> 状态：Phase 8 已在 `65248c2` 部署上完成用户指定的“题库母题 → 错题本 → Digital Assistant → 变式并保存”单路径 E2E。新增 Phase 9–10 是 TeX 工作台与 PDF 编译，不引入真实 AI 调用。

## 1. 执行规则

1. **Phase 0–8 已完成**；下一阶段只实现“学生选题 → 生成可编辑 Workbench `.tex` 项目 → TeX Live package/编译/PDF 预览”。先由协调者冻结共享的数据/API/TeX 文件契约，再启动并行工作包。
2. **只按大型里程碑提交**：Phase 9（选择题目并在 Workbench 生成 `exam.tex` 与 `solutions.tex`）集成验收后提交一次；Phase 10（可扩展 TeX Live packages 与隔离 PDF 服务）集成验收后再提交一次。不按切片/子阶段 commit，不临时 amend 含有其他工作的提交。
3. **并行以文件互斥为硬条件**：每个工作包明确完整模型名 **GPT-6 Luna**、目标、可写文件白名单、禁止文件、输入/输出契约、测试责任。一个文件同一时间只有一个 owner；契约冻结后，纯 service/template/UI/worker 可并行实现。
4. 共享注册入口 `app.py`、迁移注册 `utilities/schema_migrations.py`、现有 `student_wrong_question_routes.py` 和总集成测试由协调者独占；并行包通过新模块与依赖注入集成，不得同时改共享入口或彼此文件。
5. 独立单元测试、TeX golden tests、前端静态/UI contract tests 可并行；共享 DB integration、schema migration 和阶段集成测试串行运行。任何并行包不得启动真实 7000 流程、写共享 DB 或发真实模型请求。
6. 当前工作树仍有多项与本计划无关的未提交/未跟踪内容；保留其内容。每个里程碑只按文件清单显式暂存，绝不纳入他人计划、`Papers/` 或其他 outputs。
7. **减少全量测试**：每个 work package 运行自己的定向测试；Phase 9 只跑串行的 source→TeX project 集成集合，不跑全量。只在 Phase 10 大里程碑末尾串行跑一次 `pytest -q`；若仅局部失败，优先复跑失败测试，不因小修补重复全量，只有公共基础面变化才讨论再跑。
8. Phase 9/10 题型归组、TeX 输出、图片打包、package profile 与 PDF worker 全用合成数据/mock compiler 或隔离本地 TeX 编译，无真实 AI。后续 7000 真实验证需单独授权；不把旧 Phase 8 的单次 AI 授权扩大为新流程授权。

## 2. 阶段与切片总览

| 阶段 | 切片数 | 目标 | 阶段提交门槛 |
|---|---:|---|---|
| 0. 设计与契约 | 1 | 完成产品边界、导航映射、数据与 AI 反馈设计、验收和参考依据 | 设计/执行计划入库；无业务代码变化 |
| 1. 导航与命名 | 3 | 按指定次序调整桌面导航，并统一题库/卡片/助手中的入口名称；保留薄弱点入口 | 角色、移动导航和路由渲染定向测试通过 |
| 2. 错题本翻卡 | 3 | 错题正面/背面展示；翻面直接显示当前学生可见的答案、解析/步骤，不触发 AI | 权限、空答案、未核验答案、键盘/触屏翻转测试通过 |
| 3. 专属题库筛选与关联 | 4 | 学科/题型/原题来源筛选与分页；同源题、相似系统题和已保存变式建立可解释关联 | 过滤契约、相似题权限和不自动复制的回归通过 |
| 4. 作答记录与 AI 批改 | 5 | 逐次保存个人作答；异步结构化评分；按未练/批改中/已完成/失败筛选 | 模拟器覆盖 verdict/超时/重复请求；隐私、CSRF、限额测试通过；不自动标记掌握 |
| 5. 错因事件与个人分析 | 4 | 错误成为可确认/驳回的个人练习候选；按学科、题型、考点和错因汇总 | 与老师成绩/官方错题隔离；小样本抑制与跨学生隔离通过 |
| 6. 错题抽取专属知识卡 | 4 | 复用现有查重/建议/采纳流程，为学生个人卡组增加错题血缘、学科与类别 | 系统订阅卡只读、个人卡归属、重复卡、来源失效回归通过 |
| 7. 掌握淡出与调度 | 3 | 为专属题库提供可逆的学习状态和到期维护；从主列表逐渐淡出但不删除 | 不同日期连续正确、错误回退、过期再现和全量测试通过 |
| 8. 在线统一 UI 审计 | 2 | Phase 0–7 推送部署后，在 `:7000` 验收一个合成学生的指定流程 | 已完成：银行题收录、错题本、Digital Assistant、变式保存；调用和截图见 LaTeX/Workbench 研究记录 |
| 9. 母题组卷生成 TeX Workbench 项目 | 8 | 学生按母题选择各来源题，自动按题型分组、连续编号、附带可用图片，建立含 `exam.tex` / `solutions.tex` 的私有可编辑项目 | 项目 owner/source 权限、图文快照、答案分离与 TeX golden tests 通过；**不编译 PDF** |
| 10. TeX Live package 扩展与 PDF 编译 | 6 | TeXPage 式源码/PDF 双栏工作台；版本化 TeX Live engine 与 package layer；隔离编译 job、PDF.js 预览/下载 | package 扩展与 artifact 私有；沙箱/超时/资源限制/跨用户隔离通过；阶段末唯一一次全量测试 |

**原实施：9 阶段、29 切片，Phase 0–8 全部完成。新增：2 个大阶段、14 切片；全计划累计 11 阶段、43 切片。** 新增实现将进入 Phase 9，不重开已验收线上路径。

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

### Phase 4 — 作答记录与 AI 批改（5 切片，已实现）

| 切片 | 交付 | 可写文件 | 禁止触碰/依赖 | 并行关系 |
|---|---|---|---|---|
| 4A attempt schema/store | 新增逐次作答、幂等键、request hash、grader 状态、私有作答文本和限额查询；多学生/变式外键与删除级联；冻结 store API；重启时将中断队列任务同步标失败 | 协调者独占 `db.py` 恢复逻辑、新 schema migration、`utilities/schema_migrations.py` 注册、`utilities/deletion.py` 清除学生个人 attempt/变式、新 `utilities/student_practice_attempts.py` 与 migration/service test | 不改 grader/API/UI；只新增 owner-scoped 表与访问，不重写旧变式存储 |
| 4B grader service | `grade_answer(question, student_answer, api_url, api_key, model, usage_hook)` 返回结构化 verdict/confidence/score/feedback；受控选项确定性评分；低置信映射 `uncertain`；provider 调用只用 mock/stub 验证 | GPT-6 Luna owner 独占新 `utilities/student_practice_grader.py`、专用 prompt 文件/`prompts/manifest.toml` 条目和 grader service test | 不改 DB/API/模板；隐私安全 usage hook 仅记录 token/延迟，不保存原始学生答案/请求/响应；无真实模型调用 |
| 4C attempt API | `POST /student/practice-questions/<variant_id>/attempts` 接受本人作答+idempotency key，返回 202/已有 attempt 与 `status_url`；用现有 AI task queue 入后台；`GET /student/practice-attempts/<attempt_id>` 只读本人状态/反馈；latest 状态枚举 `not_started/pending/completed/uncertain/failed` | GPT-6 Luna owner 独占 `student_variant_routes.py`、`app.py` 队列注入、`utilities/student_wrong_question_variants.py` 查询更新、`ai_usage.py` 操作标签与 route test | 不改 `utilities/assistant.py`/MCP 和前端模板；不写教师成绩/错题正式判定 |
| 4D 作答与反馈 UI | 输入/显式提交、轮询 `status_url`、loading/成功/不确定/失败/重试；服务端筛选未练/批改中/已完成/不确定/失败；断网保留输入和幂等 key；结果可在本人卡片回看 | GPT-6 Luna owner 独占题库模板、`static/student_variant_bank.css`、`static/student_variant_practice.js` 和 UI tests；Phase 3 已结束后可复用这些文件 | 只消费冻结 attempt schema/API；不自动产生掌握状态；page load 不启动 grader，只可按需读回已存在 attempt |
| 4E 整体安全回归 | 作答/结果不跨学生、空答不提交、重复 POST 幂等、队列/模型失败不丢答案、不改教师成绩；检查 AI usage 无原始题答载荷 | GPT-6 Luna owner 独占新增 `tests/test_student_practice_attempt_flow.py` | 不改业务代码；协调者合并后串行定向测试 |

Phase 4 定向测试：attempt schema/store、prompt/grader、异步 route/idempotency、状态筛选、UI contract、官方成绩隔离共 75 项通过；`static/student_variant_practice.js` Node 语法检查通过。所有 grader/provider tests 使用 mock/stub，无真实模型调用。

### Phase 5 — 错因事件与个人汇总（4 切片，已实现）

| 切片 | 交付 | 可写文件 | 禁止触碰/依赖 | 并行关系 |
|---|---|---|---|---|
| 5A 私人错因 ledger | migration v25；每个 incorrect/partially_correct attempt 最多一条 pending event；列含 `student_id/attempt_id/variant_id/subject/question_type/concepts_json/source_type/source_record_id/category/candidate_text/student_text/status/timestamps`；attempt 原始反馈不可变 | 协调者独占 `utilities/student_practice_migrations.py`、`utilities/schema_migrations.py`；GPT-6 Luna owner 独占新 `utilities/student_practice_errors.py` 与 store test；冻结 `create_candidate/get_event/review_event` API | 有 AI `possible_error` 时仅作候选；候选文案为空时允许学生自行填写；`uncertain/correct` 不建错因；受控 category 为 `unclassified/concept_gap/misread/method/calculation/language/careless/other`；不写错题官方结果/教师成绩 | store contract 冻结后与 5C 分文件并行 |
| 5B 学生确认 API | attempt 完成后调用 5A store 创建候选；本人用 `POST /student/practice-errors/<event_id>/review` 以 confirm/category/student_text 或 dismiss 进行确认/更正/驳回；不确定/低置信结果不自动建错因 | GPT-6 Luna owner 独占 `student_variant_routes.py` 完成回调/本人 review endpoint 与新 `tests/test_student_practice_error_routes.py` | owner-only/CSRF/idempotent；空候选必须由学生补充说明后才可确认；仅更新个人 error event，绝不写 `questions.verdict`、`exam_scores` 或现有 teacher report | 依赖 5A store contract；之后再接 UI |
| 5C 本地错因分析 | `summary(db,student_id,subject,question_type,window_days)` 聚合当前学生 confirmed event；按类别/考点/题型/时间窗统计；至少 3 条才显示趋势，小样本明确显示“数据不足” | GPT-6 Luna owner 独占新 `utilities/student_practice_error_analytics.py` 与 aggregation tests | 不调用模型；pending/dismissed 不进入确认趋势；禁止跨学生 join/聚合 | 可与 5A 并行；依赖 5A schema |
| 5D 学习汇总 UI | 显示 pending review 数、已确认的个人错因分布与样本数；点分类可返回相应筛选题目；卡片候选可确认/更正/驳回 | GPT-6 Luna owner 独占题库 `templates/student_variant_bank.html`、`static/student_variant_practice.js`、`static/student_variant_bank.css` 与 UI tests | 明确标“个人练习/AI 候选”，教师正式错题/成绩另行展示；不自动改掌握 | 5B review DOM/API 冻结后依赖 5C 聚合 contract，可与 route test 分文件并行 |

Phase 5 定向测试：error migration/store/API、confirmed-only aggregation、小样本抑制、历史错因深链与 UI contract 共 45 项通过；无真实模型调用。

### Phase 6 — 从错题创建个人知识卡（4 切片）

| 切片 | 交付 | 可写文件 | 禁止触碰/依赖 | 并行关系 |
|---|---|---|---|---|
| 6A 血缘与类别 schema | migration v26；`flashcard_notes` 增加受控 category 与 `source_type/source_id/part_key/source_hash/source_snapshot`；新增 practice-error 两阶段 token/quota 表；旧卡默认值不变，source 失效不级联删已采纳卡，删学生账号时显式清除其个人卡与建议 stage | 协调者独占 `utilities/schema_migrations.py`、`utilities/student_practice_migrations.py`、`utilities/deletion.py` 与 migration test | 不改系统订阅权限或旧卡内容；不把 attempt answer 写到系统卡；lineage source id 不设外键以保留快照 | 完成 |
| 6B 错因候选建卡 service/API | 仅从本人 confirmed event 生成可编辑建议；复用 `card_suggestions` 本地召回/语义判重/缺口生成；独立两阶段 token 绑定用户/session/event/input+catalog fingerprint，quota 按 event；只有显式 adopt 才写卡；系统卡完整覆盖时不再建议重复卡 | 新 `utilities/student_practice_error_cards.py`、`student_practice_card_routes.py`、`app.py` 注册与 route/service tests | 系统卡只读；候选不自动写 flashcards；不调用 teacher grading 或改 official rows；原题失效时用 event/variant snapshot | 完成；依赖 6A |
| 6C 卡片预览/采纳 UI | 可编辑正反面、category/个人卡组选择、来源错误事件/attempt 回链；显式按钮采纳到“我的专属卡片”；个人卡页可按受控 category 筛选并展示血缘，可按 variant_id 精确返回来源练习 | 个人卡片 template/partial、`student_variant_bank.html`、`student_cards.html`、`student_variant_routes.py`、variant query、`static/student_practice_card_suggestions.js`、相关 CSS 与 UI tests | 不改 6B route/service；系统订阅卡继续只读；必须用户显式点击采纳 | 完成；依赖 6B API |
| 6D 血缘/重复/删除回归 | 验证跨学生拒绝、语义重复提示、source 删除仍保留已采纳卡、同卡组精确 hash 去重、删学生时清理个人卡且保留系统卡、老数据默认类别 | 新 migration/API/UI integration tests | 不改业务代码；协调者集成后串行定向测试 | 完成；Phase 6 集成定向 148 项通过 |

### Phase 7 — 掌握淡出与调度（3 切片）

| 切片 | 交付 | 可写文件 | 禁止触碰/依赖 | 并行关系 |
|---|---|---|---|---|
| 7A variant spaced state | migration v27 新增 owner-scoped state/review ledger；复用 `utilities/flashcards.schedule`；显式 Again/Hard/Good/Easy 自评驱动；题目内容 hash 变化重置旧证据；阈值从 app config 可调 | `utilities/student_practice_migrations.py`、`utilities/schema_migrations.py`、`utilities/student_practice_scheduler.py`、`student_variant_routes.py` 与 pure/store tests | 不改 attempt verdict、错因事件或教师成绩；AI verdict 不调用 scheduler；history 不存答案 | 完成 |
| 7B 到期/淡出 UI | due 优先排序；默认队列淡出未到期 mastered、到期重现；可切换 mastered/all；Again/Hard/Good/Easy 明确为学生自评并展示状态与下一次时间 | `utilities/student_wrong_question_variants.py`、题库 `student_variant_routes.py` / template / CSS / scheduler JS 与 UI tests | 不因淡出删除题目；不以 AI correct 计算掌握；disabled feature 时不淡出 | 完成；依赖 7A contract |
| 7C 调度/整体验收 | 同日重复、跨日成功、lapse 回退、题目 hash 变化、换学生/清历史、due-first/high-load；完成一次串行全量测试 | scheduler integration 与 migration regression tests | 不改既有用户数据/不 reset 数据库；测试只用合成数据与 stub clock | 完成：定向 159 项通过；全量首跑 1,733 passed/1 个旧 migration 计数断言失败/172 subtests 通过，更新为依据 registry 长度断言后 migration suite 15 项通过 |

阈值先由配置/feature flag 控制，首批真实留存数据审阅后再校准；不在 Phase 7 自动写成绩或正式错题本。

### Phase 8 — 7000 真实 API / 统一 UI 审计（2 切片）

1. 8A 预检：Phase 0–7 全部提交并 push 后等待 10 分钟；核实 7000 的部署版本、测试账号、数据隔离与模型配置；目标版本/账号不符则停止。**完成**：确认版本 `65248c2`，管理员账号可用，系统 AI 密钥已配置且非演示模式；创建合成教师/学生及独立英语测试课程，只把合成学生加入该课程。
2. 8B 在线 UI 审计：用户授权的单条合成学生路径，真实 AI 仅用于该路径；不做额外探索或手动重试。记录调用数、模型/延迟/费用、结果与截图。**完成**：走系统题库第 32 题 → 统一错题本 → 题目上下文 Digital Assistant → 生成 1 道英语变式并保存到个人题库。AI 请求与截图见[Phase 8 / LaTeX 调研记录](latex-workbench-and-pdf-service-research-2026-12-14.md)。

说明：曾准备的图片上传分支在浏览器本地预览阶段报“图片无法读取”，识别表单未提交、没有产生模型调用；按用户指定改走系统题库分支，未重试 OCR。线上本次不包括 AI 批改、错因复核、知识卡采纳或掌握调度；这些功能的自动化回归已在 Phase 4–7 定向测试中覆盖。本记录不保存账号口令。

### Phase 9 — 母题勾选并生成可编辑 TeX Workbench 项目（8 切片）

**契约冻结（9A，协调者先完成）**：一个选择项表示一个当前学生可见的“母题/顶层题”，可携带 0..N 个已收录小问 key。来源适配器覆盖统一错题本 `homework/bank/school/manual`；专属题库的已保存变式按单题适配，不伪造母题/小问关系。标准化 `ResolvedPaperQuestion` 包含 owner、source type/id、parent/part keys、题型分类、题干/答案/解析片段、图片 asset refs、revision/content hash、原始顺序。服务端每一步重新核验 owner 和来源权限，不信任浏览器发来的题干、答案、图片路径或题型。

| 切片 | 交付 | 可写文件 | 禁止触碰/依赖 | 并行关系 / 测试 |
|---|---|---|---|---|
| 9A 选择/输出/排序契约冻结 | 冻结母题/小问选择 semantics、source adapter 接口、题型 mapping、manifest 与生成产物；顶层题按题型稳定分组后全局从 1 连续编号，小问保留子编号；题目与答案编号一一对应 | 协调者仅更新 Planning / contract fixture | 不改路由、schema、UI；题型缺失映射到“其他”，不能调用 AI 猜题型 | 所有 9B–9G 的并行前置；提交 contract tests/fixture |
| 9B Owner-scoped source resolver | 重新查询当前可见来源；还原母题上下文与已选小问；解析图、答案和 revision/hash；生成安全图片快照 | 新 `utilities/student_paper_sources.py`、新 source-service tests | 不改 `student_wrong_question_routes.py`、`app.py` 或模板；复用 `selected_cards` 的授权逻辑但不改变旧打印预览 | 冻结 DTO 后可与 9C/9D/9F/9G 并行；source fixtures 定向测 |
| 9C 题型聚类与 TeX 内容生成 | 纯确定性 mapping：按配置顺序聚类、顶层题号连续自增、子题保持层级；生成 `exam.tex`（题目/作答区）与 `solutions.tex`（同编号答案/解析），无 AI 改写 | 新 `utilities/student_paper_tex.py`、新 `templates/latex_exam.tex.j2`、`templates/latex_solutions.tex.j2`、TeX golden tests | 不读取其他学生数据、不写 project DB、不编译 PDF；TeX 特殊字符必须安全转义，公式只允许显式 LaTeX source field | DTO 冻结后可与 9B/9D 并行；Golden tests 覆盖聚类/题号/答案分离/转义 |
| 9D Workbench project store | migration v28；创建私有 project、文件 revision、source manifest、engine/TeX Live/package manifest；保存源码文件与图片 asset hashes；仅 owner 可读写/下载 | 新 `utilities/student_tex_workbench_migrations.py`、新 `utilities/student_tex_workbench_store.py`、store/migration tests | 不在该切片注册 migration 到共享 registry；不处理 UI/compile；source ID 无跨用户引用 | 冻结 project/file API 后可与 9B/9C/9F/9G 并行；由 9H 统一注册 v28 |
| 9E Workbench project API | `POST` 从已选 source refs 重新解析并创建 project；`GET`/`PUT` 仅访问本人 project/files，明确返回 `exam.tex`、`solutions.tex`、asset/manifest；revision conflict 用 409 | 新 `student_tex_workbench_routes.py`、独立 route tests（用 fake store/resolver） | 不注册到 `app.py`；不返回另一学生资源、不执行编译、不接受客户端直接提供答案/图片路径 | 冻结 URL/JSON contract 后可并行开发；业务集成依赖 9B–9D |
| 9F 组卷入口与确认 UI | 复用错题本母题选择与现有 `paper-compose` 题篮；在生成临时打印预览之外增加“创建 Workbench 项目”；确认选择范围、题型分组和图片策略 | 仅 `templates/student_paper_compose.html`、新增 `static/student_paper_workbench_launch.js` / CSS 与 UI tests | 不改 `student_wrong_questions.html/js`、后端或现有打印预览；不发送题目全文 | 冻结 9E contract 后可与 9B–9E/9G 并行；前端 API 使用 deterministic mock |
| 9G TeX Workbench 编辑 UI | TeXPage 风格文件树、源码/PDF 占位双栏、`exam.tex` 与 `solutions.tex` 切换、可编辑与保存状态、package manifest 信息；PDF compile 在 Phase 10 前显示未启用状态 | 新 `templates/student_tex_workbench.html`、新 `static/student_tex_workbench_editor.js/css`、UI tests | 不改已有 teacher `exam_workspace`、不复制其 role/权限；不得新增可公开访问的源文件 URL | 9E API contract 冻结后可和 service/route 切片并行；用 mock project fixture |
| 9H Source→Workbench 集成验收 | 统一注册 student routes 与 v28 migration；检查跨学生拒绝、母题去重、selected parts、题型排序/全局题号、图片路径、exam/solutions 分离、源码保存与返回来源 | 协调者独占 `app.py`、`utilities/schema_migrations.py`、新的 integration tests | 不改现有 `exam_workbench_routes.py`、teacher 工作台、Phase 0–8 历史功能；不跑全量 pytest | 依赖 9B–9G；串行阶段集成集合通过后，结束 Phase 9 并一次提交 |

**自动附图策略**：bank/school 等已发布题目的可见题图自动复制到项目 `assets/`，保留页码/裁剪信息；homework/manual 原始扫描可能含学生手写作答，优先使用授权的干净母题图/题目裁剪图。若只有含作答的整页图，组卷前显示裁剪预览/单次确认或排除选项；不静默把手写答案嵌入空白试卷。项目默认私有。

**9 阶段并行图**：9A 先冻结 DTO/API/TeX manifest；随后 9B/9C/9D/9F/9G 可并行，9E 按已冻结接口独立实现并用 fake service 测试；9H 才触碰 `app.py` 与共享 migration registry。各 slice 不提交；Phase 9 集成绿后提交一个 milestone commit。

### Phase 10 — TeX Live packages 与 PDF 编译服务（6 切片）

Phase 10 的共享 API 冻结 `CompileJob`（project/revision/package profile/engine/version → queued/running/succeeded/failed；只返回 owner-scoped PDF/log summaries）。TeXPage 风格默认 XeLaTeX、可选择 pdfLaTeX/LuaLaTeX；package profile 可扩展 CTAN package，不以固定 allowlist 限制，同时保留安全隔离。

| 切片 | 交付 | 可写文件 | 禁止触碰/依赖 | 并行关系 / 测试 |
|---|---|---|---|---|
| 10A TeX Live worker runtime | 隔离非 root worker image、版本化 engine image/TeX Live cache、临时目录和资源限制；无网络编译、关闭 shell escape | 新 `services/latex_worker/**`、新 `deploy/latex-worker.Dockerfile` / worker config、worker tests | 不改主 app routes/Workbench UI；不接受任意命令行或任意目录挂载 | 冻结 CompileJob 后可与 10B/10D 并行；worker tests 使用合成 `.tex` |
| 10B Package resolver/cache | project package manifest/lock；受控 CTAN mirror 上的可增量 package layer 构建、hash 缓存和 engine/TeX Live 兼容性；支持 project-local `.sty/.cls` | 新 `utilities/student_latex_packages.py`、package builder scripts/cache tests；若需 schema，用新迁移 helper 文件交 10F 注册 | 不在编译容器内每次运行 `tlmgr` 或用户 shell；包层不可变、来源可追溯 | 冻结 CompileJob/package manifest 后与 10A/10D 并行；mock mirror/registry tests |
| 10C Compile job API/orchestration | 新建 job、轮询状态、取消/超时、写 usage/resource metadata；编译后私有 artifact 保存与下载权限校验 | 新 `student_latex_compile_routes.py`、新 `utilities/student_latex_jobs.py`、route/service tests | 不注册共享 app、不改 worker 镜像/前端 partial；不返回跨 owner job 或文件 | 依赖 10A/10B contract；可先用 fake worker 并行开发 |
| 10D PDF.js preview/compile controls | Workbench compile/cancel/status UI、错误行导航、PDF.js 同源 artifact 预览/下载；编译失败保留源码与上一份标为旧版的 PDF | 新 `_student_latex_pdf_preview.html`、新 `static/student_latex_compile.js/css` 与 UI tests | 不修改 9G editor files；只消费冻结的 compile API，不触发真实 AI | 冻结 CompileJob API 后与 10A/10B/10C 并行，用 fake server response |
| 10E 安全/压力/包扩展回归 | 包安装供应链、恶意 TeX 文件路径、超时/高内存、PDF 页数/尺寸上限、worker 重启、不同 TeX Live/engine/package profile | 独立 `tests/test_student_latex_worker_security.py`、package tests、compile integration tests | 不修改生产服务文件；限资源本地容器/离线 fixture，不访问任意 CTAN URL | 依赖 10A–10D contract freeze；定向测试可分包并行 |
| 10F 完整集成/发行门禁 | 注册 compile routes、必要 migration/queues、验证学生 owner 和 package/project/revision 端到端；更新 deploy 配置；集中执行唯一一次全量 pytest | 协调者独占 `app.py`、`utilities/schema_migrations.py`、deployment registry、跨包 E2E tests | 不启动真实 AI；不改学生/老师既有数据；全量测试只由协调者单进程跑一次 | 依赖 10A–10E；全量绿后完成 Phase 10 并提交一个 milestone commit |

**10 阶段并行图**：10A worker runtime、10B package layer、10D PDF.js UI 在 API contract 冻结后文件互斥并行；10C route/job 可用 fake worker 并行写；10E 在 schema freeze 后分组并行测试；10F 只负责共享注册与集成。Phase 9 完成后先提交一次；Phase 10 全量测试完成后再提交一次，不在 slice 中间提交。

## 4. 并行开发模板与每阶段提交规范

每个 GPT-6 Luna 并行工作包启动前必须提供以下内容：

```text
目标 / 冻结接口契约 / 可写文件白名单 / 明确禁止文件 / 是否允许测试 / 所属阶段切片 / 预期回报
模型全名：GPT-6 Luna（provider/model：hai-openai/gpt-6-luna）
```

- Phase 0–8 为历史阶段，不重开其文件 owner。新工作**最大化按白名单文件并发**：Phase 9 先由协调者冻结 9A 契约，再并行 9B source resolver、9C TeX generator、9D project store、9E routes（mock 依赖）、9F composer UI、9G workbench UI；各任务只拥有表中列明的不同文件。9H 由协调者独占 `app.py` / migration registry 做注册集成。
- Phase 10 先冻结 CompileJob/package manifest；之后 10A worker image、10B package layer、10D PDF.js UI 可并行，10C compile routes/job service 用 fake worker 开发，10E 按独立测试文件并行。10F 由协调者独占共享 route/migration registry 集成。
- 任何共享文件只有一个 owner；新模块通过 dependency injection / frozen DTO 集成。任何并行包不得同时编辑 `app.py`、`utilities/schema_migrations.py`、既有学生错题源路由或彼此的模板/测试文件；不得重排/清理其他工作区改动。
- 各切片跑自身快速单测/语法检查；Phase 9H 串行跑 source→TeX project 定向集成，不跑全量；Phase 10F 集中串行跑唯一一次全量 `pytest -q`。并行单测不得共享数据库或覆盖同一 artifacts。
- **仅在大型阶段结束提交**：Phase 9H 全部验收绿后，显式暂存 Phase 9 白名单并做一个 milestone commit；Phase 10F 全量验收绿后再做一个 milestone commit。切片中间不 commit；`git diff --check`、明确 `git add` 文件清单、不暂存 `Papers/`、其他 `outputs/` 或无关计划仍为强制要求。

## 5. 当前执行状态

- Phase 0 设计稿与本计划已在 `f312b1c` 提交。
- 原计划 Phase 0–8（9 阶段、29 切片）已完成并提交；Phase 8 已完成指定 7000 路径与在线调研记录。
- 后续新增 Phase 9–10（14 切片）：Phase 9 生成母题聚类的 `exam.tex` / `solutions.tex` Workbench 项目；Phase 10 建立 TeX Live 可扩展 package 与 PDF worker。当前只完成计划和契约边界更新，未启动新代码实现；Phase 9A 冻结后再启动互斥文件并行包。
- Phase 7 全量测试已串行执行 1 次；迁移版本硬编码断言已修正并定向复测通过。新增 Phase 9 不跑全量；只在 Phase 10 大阶段末尾再跑一次全量测试。
