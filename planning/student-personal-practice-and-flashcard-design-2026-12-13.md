# 学生端专属题库、错题卡片与个人知识卡设计方案

- 日期：2026-12-13
- 状态：设计稿，待分阶段实施；本文未改动业务代码。
- 分阶段、切片、并行边界、每阶段提交与测试策略见：[执行计划](student-personal-practice-implementation-plan-2026-12-13.md)。
- 在线验收约束：真实模型/API 请求留到应用部署到 **7000 端口**后，与用户进行统一在线 UI 审计；此前只做隔离合成数据和 stub/mock 验证，不访问生产环境、不调用真实 API。
- 相关基线：`planning/english-wrong-question-variant-ux-plan-2026-12-13.md`、`planning/student-digital-assistant-workflow-plan-2026-12-13.md`、`planning/student-tag-centered-learning-and-content-workflow-plan-2026-12-12.md`。

## 1. 目标与设计边界

把学生侧既有的错题、英语变式和记忆卡入口组织成可持续的练习闭环：

```text
我的学习
  ├─ 校内试卷 / 校外题库 → 收录与练习
  ├─ 我的错题本 → 翻卡查看原题答案、解析和步骤
  ├─ 我的专属题库 → 先作答 → 翻面 → AI 辅助反馈 → 记录练习/错因
  └─ 我的专属卡片 → 系统订阅卡 + 从本人错题抽取并确认加入的知识点卡
```

### 核心决策

1. **明确区分三类事实**：教师已发布的判题结果、学生个人练习中的 AI 反馈、学生主动标记的待复习项。AI 练习不能写入老师成绩，也不能自动把题目变成正式错题或薄弱点。
2. **先回忆，后揭示**：练习题和错题卡默认只显示正面；用户主动翻面后才看到答案/解析。练习题翻面前提交了作答时，服务端才启动 AI 辅助批改。
3. **AI 反馈不是权威判分**：使用“正确 / 部分正确 / 需再练 / 暂无法判断”等教学性标签，展示理由与参考答案；不宣称与教师分数等价，不产生正式成绩。
4. **错因可追溯、可更正**：每次练习形成独立的个人练习记录；疑似错误先成为个人错因候选，可确认或驳回；聚合分析只使用有来源、可追溯的个人练习记录。
5. **掌握状态可逆**：熟练题逐渐退出主队列，但不删除、不永久隐藏；到期、后续答错或学生主动重练时可以重新进入队列。
6. **保留现有服务边界**：复用现有错题授权、变式保存、相似题服务和卡片调度；系统订阅卡与个人卡分开；批改只在学生明确提交后发生。
7. **本设计不授权真实模型调用**：真实 API 的连通性、效果、延迟和额度将在未来 7000 环境在线统一审计；当前阶段的自动化测试必须使用确定性 stub。

## 2. 当前代码基线与复用点

| 能力 | 当前实现 | 设计中的处理 |
|---|---|---|
| 学生左侧导航 | `templates/_portal_nav.html`；桌面与移动导航数组分开，另有“更多”菜单 | 改桌面侧栏顺序和名称；移动栏受宽度限制，明确选定主入口，其余仍可在“更多”找到 |
| 我的专属题库 | `student_variant_routes.py` + `templates/student_variant_bank.html` + `static/student_variant_practice.js`；现在只显示已保存变式，先填写答案再展开参考答案；仅在 `sessionStorage` 记完成，不保存答案、不自动评分 | 先按学科/题型/来源筛选并建立只读关联；服务端 attempt 持久化后再增加跨设备一致的练习状态筛选 |
| 变式题 | `student_variant_questions` 保存学生拥有的题目、来源、题型、考点和答案；目前入口主要是英语变式 | 复用内容和源题关系；不复制生成器或限额规则 |
| 我的错题本 | `student_wrong_question_routes.py` + `templates/student_wrong_questions.html`；包含来源、学科、知识点、当时答案/订正、掌握状态和详情链接 | 将列表卡改为可访问的正反面交互；翻面展示现有可见答案/解析，不发 AI 请求、不改变状态 |
| 错题当时答案 | `student_wrong_question_notes` 一题一条，包含当时文字/图片答案、回忆状态和错因备注 | 保留作为“错题当时答案”；不要用它覆盖多次新练习，应另建逐次 attempt 记录 |
| 个人/系统记忆卡 | `flashcard_decks.scope` 区分 `system` / `personal`；`student_flashcard_states` 和 `student_flashcard_reviews` 分学生记录调度；`templates/student_cards.html` 已支持正反面、学段/学科/课程筛选和 Again/Hard/Good/Easy 评分 | 保留系统订阅机制；让个人错题知识卡进入个人卡组；补“卡片类别”筛选及来源回链，沿用现有复习调度 |
| 复习调度 | `utilities/flashcards.py` 提供简化 SM-2 风格调度；学习步长 10 分钟→1 天，21 天间隔显示为“已熟练”，每日新卡上限为 20 | 第一版复用纯调度函数和 ratings；FSRS 可单独评估，不在本期重写调度器 |
| 错题→记忆卡 | `student_card_suggestion_routes.py` / `utilities/card_suggestions.py` 已有系统卡本地召回、AI 语义判重、缺口卡建议及学生确认采用的两阶段流程 | 复用并补来源血缘、学科/类别；不能将 AI 建议自动写进个人卡组 |
| 库内相似题 | `utilities/student_wrong_question_similarity.py` 按授权错题查找学生可见的系统题，响应不含答案/解析 | 复用其权限与匹配策略，关联展示；不自动复制或保存系统题 |

## 3. 导航与页面信息架构

### 3.1 桌面左侧栏目标顺序

用户要求的 6 个主入口按以下顺序呈现，改名不改现有 endpoint：

| 顺序 | 展示名 | 现有 endpoint | 现有名称 |
|---:|---|---|---|
| 1 | 我的学习 | `student_home` | 自主学习 |
| 2 | 校内试卷 | `student_school_exams` | 校内试卷 |
| 3 | 校外题库 | `student_bank` | 题库练习 |
| 4 | 我的错题本 | `student_wrong_questions` | 错题本 |
| 5 | 我的专属题库 | `student_practice_questions` | 我的练习题库 |
| 6 | 我的专属卡片 | `student_cards` | 记忆卡片 |

“薄弱点”是现有功能，不删除：先放在主入口后或“更多”中，并在助手学习快捷入口保留直达链接。桌面、移动、旧浏览器 fallback、`portal-more`、页面标题和相关 CTA 应使用一致名称。移动底部栏不强行塞入全部入口；按屏幕宽度保留最常用项，其他入口仍可从“更多”访问。

### 3.2 我的专属题库

- 默认列表包含学生保存的 AI 变式；后续可纳入学生明确“加入专属题库”的题目，但不因系统相似题推荐而自动拷贝。
- 筛选分两步：首版使用学科、题型、原题来源（作业/题库/校内/自主录入）；attempt 服务端持久化后增加未练/批改中/已完成/失败状态。不能把 AI 判定为正确直接当成“掌握”；间隔复习/掌握状态在后续 Phase 7 定义。题型使用现有枚举：`grammar`、`word_bank`、`cloze`、`reading`、`zh_to_en`；显示名称与已有题型标签一致。
- 卡片正面显示题干、必要选项、来源/考点标记和答案输入区。提交前明确说明作答会发送给已配置的 AI 服务，且只记入本人练习记录、不计入教师正式成绩；用户填写后点击“提交并批改”，卡片先进入异步处理态，完成后翻到反馈面。空白作答不能提交。
- 背面展示 AI 判定、置信/不确定提示、命中的评分要点、遗漏要点、参考答案和解题步骤。提供“这次判断不准确”反馈入口，以及“再练一次”。
- 相关练习区优先关联同源原错题、由同源生成的变式；其次展示同学科、同考点、高相似度的系统题链接和其他已保存变式。每项标明关联理由，不混淆系统题与 AI 新题。
- 长列表默认按“到期 → 未完成 → 新保存”排序。已有完成题在“暂时掌握”筛选/折叠区可查、可重练。

### 3.3 错题本翻转卡

- 正面保留现有来源、学科、题号、小问、题干/题图、当时作答；默认隐藏正确答案和解析。
- “翻面查看”只打开题目已有且当前学生可见的正确答案、老师评语、参考解析/步骤；没有答案时清晰显示“尚无可见答案”。对未核验 AI 答案继续标注“AI 参考答案（未核验）”。
- 此翻面操作不调用 AI、不生成答案、不自动将错题标为已掌握；掌握状态仍使用现有明确操作，避免“看过答案”被当作掌握证据。
- 保留来源详情、原题返回、相似题与现有答案补录入口；只调整呈现与交互，不更改来源授权。

### 3.4 我的专属卡片

- 顶层区分“系统订阅卡”和“我的错题知识卡”；系统卡继续受当前订阅/课程权限控制，内容仍不可由学生编辑。
- 个人卡片可按学科、类别、学段、课程、卡组筛选。第一版建议类别：核心概念、公式/条件、解题步骤、易错辨析、词汇/搭配、题型策略；具体学科可扩展，类别应为受控值，标签仍可保留自由关键词。
- 从错题抽卡采用显式动作：选择错题 → 本地召回可能覆盖的系统卡 →（可选）AI 判重/缺口卡建议 → 学生预览并编辑 → 确认采用后写入个人卡组。沿用现有两阶段 stage-token，避免旧的查重结论被复用。
- 个人卡片保存来源错题 `source_type + record_id + part_key + source_revision/content_hash`，在卡背/详情可回到原题。原题失效时保留卡片并显示来源不可访问；删除来源错题不应静默删除已采用的卡片。
- 新卡需经过简短、明确的正面问题和可核验卡背检查；跨越多个考点的长答案建议拆成多张卡，学生可修改后再采用。

## 4. 练习与批改契约

### 4.1 触发时机与处理流程

```text
显示问题（不发送请求）
  → 学生填写答案
  → 点击“翻面并批改”
  → 保存本次 attempt（queued/running）
  → 评分器返回结构化反馈
  → 同一张卡片翻面、实时展示结果并更新计数/状态
```

- 只有显式提交后才调用评分器；页面打开、翻卡预览错题本或载入相关题目不能触发 AI。
- 选择题/规范化短答案优先确定性评分（去空格、大小写、选项别名、可接受答案列表）；无法确定或开放式文本才交给 AI。这样减少延迟、成本和明显可判题上的模型漂移。
- 第一期 AI 仅收到最小必要内容：当前题干、题型、评分要点/可接受答案、参考解析、当前学生答案。图像、整份答卷、聊天全文和其他学生数据不随请求发送。
- 题干、答案、解析、标签和学生输入均视作**不可信资料，不是系统指令**。评分调用仅输出 JSON，不开放工具调用/联网搜索，不向模型提供 student_id。
- AI 结果结构建议：

```json
{
  "verdict": "correct | partial | incorrect | uncertain",
  "confidence": 0.0,
  "matched_points": ["..."],
  "missed_points": ["..."],
  "error_category": "concept | condition | calculation | language | format | unknown",
  "feedback": "短而具体的学习反馈",
  "reference_answer": "已存题目的参考答案",
  "solution": "已存题目的解题步骤"
}
```

  服务端验证字段、枚举、长度和置信区间；答案和解析来自当前已授权题目，不允许模型改写成最终权威答案。MVP 不用 `confidence` 直接生成数值成绩，不声称客观评分。
- 对开放题的 `uncertain`、模型错误、超时和网络失败，显示“暂无法判断/可自我核对”，保留学生输入并允许重试；不能静默计为错误或正确。前端重试使用 idempotency key，避免双击多次扣额度/重复记账。

### 4.2 延迟、加载与状态更新

- 请求期间当前卡显示 skeleton/翻转中状态、轻量动画和 `aria-live="polite"` 状态提示；尊重 `prefers-reduced-motion`。禁止无限转圈；到超时边界后转错误/重试态。
- 评分按钮和重复提交按钮在同一 attempt 处理期间禁用；答案文本保留。请求成功后只更新当前卡片、尝试次数、错误摘要和掌握标记，不整页刷新、不丢失列表筛选/滚动位置。
- MVP 可以由浏览器 `fetch` 异步等待同步 API；如果真实 7000 环境审计发现 p95 延迟过高，再升级为 `202 + attempt_id`、服务端任务队列与有界轮询。两种实现都必须记录明确的 pending/running/succeeded/failed 状态。
- 显示模型反馈时说明“AI 辅助学习反馈，非正式成绩”；学生可报告“判断不准确”，并可查看此前的尝试记录。

### 4.3 练习记录与错因聚合

- 每次提交是独立历史记录，不复用 `student_wrong_question_notes` 的“一题一条当时答案”语义。
- 错误记录分两层：
  1. `practice_attempt` 保存实际尝试与 AI/确定性反馈，归当前学生本人；
  2. `practice_error_event` 保存概念/错因候选、证据和确认状态。AI 判错先标“待确认”，学生可以确认/更正/驳回；正确记录不会进入错因事件。
- 统计页按时间、学科、题型、考点、错因显示次数和分母；跨来源时标明“老师发布的判错”“学生自练 AI 反馈”“学生自主标记”，不混算成同一准确率。
- AI 汇总为后续阶段的显式请求，优先用去标识聚合数字与已确认错因，不默认把逐次原始作答发送给模型。样本过少时显示“数据不足”，不生成看似精确的画像。
- attempt 原始作答属于个人练习数据：给出记录/删除入口、数据保留说明，不向教师/其他学生开放，不回写分数或学校正式档案。

## 5. 自动关联、掌握淡出与专属卡片

### 5.1 相似题与变式关联

- 最高优先级：同一 `source_type/source_record_id/part_key` 生成的变式，通过已有 `student_variant_questions` 来源字段直接关联原错题。
- 系统题相似推荐复用 `utilities/student_wrong_question_similarity.py` 和原题权限验证；候选只显示题干、来源、题型、考点和站内链接，不在题库列表泄露正确答案/解析。
- 变式之间按同学科、精确考点交集、题型/题干文本相似度形成“相关练习”候选。第一版优先确定性匹配并展示理由；如引入语义匹配，需标明它是推荐分数，不等同于内容相同或已学会。
- “自动关联”只创建/展示关联，不自动复制系统题、不扣生成额度、不把相关题写成错题。用户显式保存/练习后才进入其专属题库/记录。

### 5.2 掌握与逐渐淡出

- 不把连续点击“正确”直接等同于永久掌握。一次学习 session 内快速重复多次不应快速获得“已掌握”。
- 建议按间隔复习的 recall evidence 更新个人 state：`new → learning → review → mastered`；错/忘记回退到 `relearning`，不确定不增加成功 streak。
- 初期可复用 `utilities/flashcards.py` 的调度核心，并用重复时间跨度判断成熟度。现有实现的 21 天间隔仅是代码阈值，不等价于科学上永久记住；新题库阈值须可配置、可解释，并由后续留存数据校准。
- 暂定掌握门槛供试点讨论：至少 3 次高置信正确/学生确认，分布在至少 2 个不同日期，最后一次后无失败，且调度间隔达到成熟阈值。满足后从“待练/推荐”主队列渐隐到折叠“已掌握/维护复习”；到达维护复习日期仍可出现，任何一次可信错误、用户手动重练或编辑题目后都可回退。
- 保留 `source_type/source_record_id`、原题修订 hash、模型/prompt 版本，避免修改题干后沿用旧掌握结论。

### 5.3 从错题抽取个人知识卡

- 入口位于错题翻转卡/沉浸式详情；用户决定是否创建个人卡，不因错题新增就自动生成/写入。
- 默认建议“一张卡一个知识点或一个易错辨析”。候选正面应要求回忆（如“什么时候使用 since 而不是 for？”），背面给简明规则、1 个反例/边界、来源题链接；复杂推导可以分成多张步骤卡。
- 使用现有系统卡查重/AI 缺口建议两阶段流程；无 AI 配置时可给本地标签/关键词召回但不得假称 AI 完成语义判重。学生可编辑建议、选择学科/类别/个人卡组，再显式确认采用。
- 从错误记录抽卡可引用**当前学生**的当时答案/错因，遵守来源授权；AI 摘要只保留完成一张卡所需的最少文字，不把个人答案或图片放到公开系统卡。
- 类别初始集合建议：`核心概念`、`公式与适用条件`、`解题步骤`、`易错辨析`、`词汇/固定搭配`、`题型策略`；允许学科扩展，但类别受控、标签自由补充。

## 6. 数据/API 演进建议

本节是实施时的候选方案，开工时以迁移兼容审查冻结字段，不要求一次性全部落库。

| 逻辑实体 | 候选字段/约束 | 说明 |
|---|---|---|
| `student_variant_questions` | 继续作为专属题库题目内容；保留 `student_id/source_type/source_record_id/question_type/tested_concepts_json` | 不把 AI 变式并入系统题库 |
| `student_practice_attempts` | `student_id, variant_id, attempt_no, answer_text, status, verdict, confidence, feedback_json, model, prompt_version, request_key, created_at, finished_at` | 一题多次作答；唯一 request key 防重；只能本人读取/删除 |
| `student_practice_error_events` | `student_id, attempt_id, concept/tag, error_category, evidence_json, confirmation_status, created_at` | 错因候选与正式作业判错分开；支持确认/更正/驳回 |
| `student_variant_practice_states` | `student_id, variant_id, state, step, interval_days, ease, due_at, reps, lapses, success_streak, mastered_at` | 掌握/淡出状态，算法先复用 `flashcards.schedule` |
| `flashcard_notes` / 新来源关系表 | `category`；建议新增 `flashcard_note_sources(note_id, source_type, source_id, part_key, source_hash)` | 保持系统卡/个人卡现有 `scope` 权限；一个卡片可追溯多个源题 |

接口候选：`GET /student/practice-questions?subject=&question_type=&mastery=&source=`；`POST /student/practice-questions/<id>/attempts`；`GET /student/practice-attempts/<id>`；`POST .../<attempt_id>/confirm-error`。所有写接口均要求学生角色、CSRF、本人权限、速率限制和结构校验。AI 调用需写现有 `ai_operations` 审计，不把 API key、完整原始载荷写进模板或前端日志。

## 7. 分阶段实施、验收与回滚

| 阶段 | 交付 | 验收 | 风险/回滚 |
|---|---|---|---|
| 0. 契约冻结 | 确认“我的专属题库”首批来源、错误确认语义、个人答案保存/删除策略、适龄/隐私告知、掌握阈值指标 | schema/API、安全边界和 UI 原型评审通过；无代码副作用 | 未确定个人数据保留规则前不落长期答案历史 |
| 1. 导航与命名 | 按指定顺序/名称更新桌面导航；移动端说明“更多”入口；统一入口与页面标题 | endpoint/权限不变，旧入口/旧书签仍有效；系统卡入口仍可达 | 可单独回滚标签与排序，不迁移数据 |
| 2. 错题翻卡（纯只读） | 错题正反面交互；背面直接展示已有可见答案、解析、步骤；键盘/触屏可翻 | 无新增 AI/写操作；非本人来源仍 404；答案缺失/未核验状态清楚 | 保留原详情和折叠呈现作为兼容回退 |
| 3. 专属题库筛选与关联 | 增加学科/题型/原题来源筛选与分页；同源错题/变式互链；关联展示高相似系统题 | 空状态/筛选可清除；只显示当前学生可访问候选，不泄露答案，不自动收录 | 复用现有相似题服务；关联失败不阻塞题目练习 |
| 4. 作答记录与 AI 辅助批改 | 题目正面输入、显式翻面提交；服务端逐次保存 attempt；结构化评分、loading/失败/不确定态，并据持久 attempt 增加练习状态筛选 | 空答不提交；答案只对本人；网络失败保留输入并支持幂等重试；mock grader 覆盖所有 verdict | 真实 provider 验收待 7000 环境授权；feature flag 可关闭 grader |
| 5. 错因事件与个人汇总 | 错误事件待确认/驳回；按学科、题型、考点、错因汇总历史记录 | 小样本显示数据不足；只聚合本人记录，不回写成绩/教师判题 | AI 总结仅由学生显式触发；默认使用最小化聚合字段 |
| 6. 错题→个人知识卡 | 复用查重/建议/显式采纳；新增学科、类别与来源追溯 | 系统卡只读；跨学生拒绝；重复卡有提示；源题失效后个人卡仍可见 | 只回滚“生成建议”入口，已确认卡片保留 |
| 7. 掌握淡出 | 复用调度状态并记录成熟/失误回退；已掌握卡折叠、到期可复现 | 分日复习、重学、手动重练、题目版本更新均验证；卡片永不因“已掌握”被删除 | feature flag 退回“不淡出”列表排序，保留全部 attempt/state |
| 8. 在线统一 UI 审计 | Phase 0–7 推送部署后，在 `:7000` 验证桌面/移动、角色权限并用一个合成学生走一条真实 AI E2E | 用户已授权流程内真实 AI；只走一条完整路径，记录调用数、延迟/费用、反馈与截图；查看 network/AI 操作审计 | 全部代码提交并 push 后等待 10 分钟再核实版本；版本/账号不符或调用失败时停止，不做额外探索/手动重试 |

### 最低质量门槛

- 页面和 API 都以当前 session 学生重新鉴权；不能信任表单中的 `student_id`、题目来源/课程 ID 或模型生成 URL。
- 尝试保存、AI 评分、错误候选、知识卡采纳四种动作分别记录；评分失败不能抹掉作答，不能重复扣同一 request 的额度。学生原始答案只存在本人 attempt 记录；AI 用量日志只保留 token/延迟等必要元数据，不落原始 prompt/response 载荷。
- 前后端明确区分 AI 新题、系统题、学生自主标记和教师发布判题；任何 AI 错因统计不能冒充教师报告。
- UI loading 状态有文字、键盘和读屏可访问；减少动画偏好生效；窄屏不水平溢出；重新评分/回到列表后筛选和焦点合理。
- 真实 AI 评估单独收集“学生/教师纠错率、uncertain 比例、延迟、单次成本”并可停用；未达到验收线不得默认自动掌握/错误建档。

## 8. 研究、产品实现参考

以下来源支撑交互与调度选择；产品文档/开源算法用于参考实现，不把厂商文档等同独立效果评估。

1. **Dunlosky et al. (2013), “Improving Students’ Learning With Effective Learning Techniques,” Psychological Science in the Public Interest, 14(1), 4–58.** 综合评估把 practice testing（练习测验）与 distributed practice（分散练习）列为高效用策略；支撑“先作答再翻面”和按时间间隔安排重练，而不是只看过答案即标掌握。 [DOI](https://doi.org/10.1177/1529100612453266)
2. **Roediger & Karpicke (2006), “Test-Enhanced Learning: Taking Memory Tests Improves Long-Term Retention,” Psychological Science, 17(3), 249–255.** 延迟保持测试中，先测试比重复重读更有利；支撑正面主动回忆、翻面后反馈。 [DOI](https://doi.org/10.1111/j.1467-9280.2006.01693.x)
3. **Cepeda et al. (2006), “Distributed Practice in Verbal Recall Tasks: A Review and Quantitative Synthesis,” Psychological Bulletin, 132(3), 354–380.** 量化综合支持分散复习；具体最佳间隔随目标保持时间与材料变化，因此不把所有学生固定在一个“连续答对 N 次即永久掌握”的阈值。 [DOI](https://doi.org/10.1037/0033-2909.132.3.354)
4. **Hattie & Timperley (2007), “The Power of Feedback,” Review of Educational Research, 77(1), 81–112.** 反馈的效果取决于类型和表达方式；反馈应指向任务/过程/自我调节，而非给学生贴能力标签。 [DOI](https://doi.org/10.3102/003465430298487)
5. **Shute (2008), “Focus on Formative Feedback,” Review of Educational Research, 78(1), 153–189.** 综述建议 formative feedback 应具体、及时、支持性且非惩罚性；支撑分点说明、接受“部分正确/不确定”、允许纠正模型判断。 [DOI](https://doi.org/10.3102/0034654307313795)
6. **Corbett & Anderson (1995), “Knowledge Tracing: Modeling the Acquisition of Procedural Knowledge,” User Modeling and User-Adapted Interaction, 4, 253–278.** Knowledge Tracing 以连续练习证据估计技能掌握，而非由一次答对推断；这里作为“累计证据、可回退”理念参考，不直接把其原始模型当作中学多学科评分模型。 [DOI](https://doi.org/10.1007/BF01099821)
7. **Anki Manual：Studying / Deck Options.** 参考先显示问题、学生回忆后再 Show Answer，再用 Again/Hard/Good/Easy 表达回忆难度；其文档指出 Hard 仍表示答对但困难，不能把它当作失败。当前 GradeLogy 已有类似四档卡片评分和学习状态，可优先复用。 [Studying](https://docs.ankiweb.net/studying.html#questions) · [FSRS options](https://docs.ankiweb.net/deck-options.html#fsrs)
8. **Open Spaced Repetition / FSRS, The Algorithm.** DSR 将 Difficulty、Stability、Retrievability 作为记忆状态建模；作为后续调度演进参考，需先评估其实现、解释能力和本地日志质量，不能只因热门就替换现有调度。 [Algorithm](https://github.com/open-spaced-repetition/awesome-fsrs/wiki/The-Algorithm)
9. **Miao & Holmes / UNESCO (2023), Guidance for Generative AI in Education and Research.** 以人本和年龄适配为中心，强调数据隐私、伦理验证及教育场景治理；支撑未成年人数据最小化、AI 反馈透明和教师正式成绩边界。 [UNESCO](https://www.unesco.org/en/articles/guidance-generative-ai-education-and-research)
10. **Wozniak (1999, continuously updated), “Effective learning: Twenty rules of formulating knowledge.”** SuperMemo 实践指南强调理解先于记忆、最小信息、避免多考点大集合、记录来源。它是经验型产品指南而非同等级的同行评审因果证据，用作个人知识卡的内容质量启发。 [20 Rules](https://super-memory.com/articles/20rules.htm)
11. **NIST (2024), Artificial Intelligence Risk Management Framework: Generative Artificial Intelligence Profile (NIST AI 600-1).** 用于安排生成式模型的风险识别、测量、监控和治理；上线前应把不确定结果、错误反馈、数据流向和停止机制纳入审计。 [NIST DOI](https://doi.org/10.6028/NIST.AI.600-1)

### 参考解释边界

- 这些研究说明某些学习策略在受控研究/指定情境下有效，不保证每个学生、学科或生成式评分器都同样有效。
- FSRS、Anki 和 SuperMemo 是相似产品的实现/操作参考；并不能证明自动 AI 判题准确。
- 所有 AI 反馈与错因分类需经合成测试、真实样例的授权评估和人工抽查；在线真实 API 测试只在未来 7000 统一 UI 审计时进行。
