# 卡片学习（Anki 风格）设计与使用说明

核对日期：**2026-12-09**。本文记录「我的卡片」与「系统卡片」的当前实现、设计取舍和理论依据；页面操作以本文和[学生手册](student.md)、[管理员手册](admin.md)为准。

## 1. 目标与范围

系统要长期服务不同学段、不同课程的学生，因此卡片不能只是「一个学生的一堆卡」，而要同时满足三件事：

1. **学生能自己积累**：导入或手写自己的卡片，按自己的理解改写。
2. **教研内容可复用**：教师/管理员维护的系统卡组一次发布，多届学生使用。
3. **个人进度不被内容更新破坏**：系统卡组修订、下架后，学生已经复习过的记录仍然有效。

当前阶段已实现：卡组、TSV 导入、手动建卡/编辑、四档复习、暂停、系统卡复制、系统卡组发布/下架、旧数据迁移。尚未实现：按讲次释放、按学段定向可见、群体统计、完整 FSRS 参数训练（见第 9 节）。

## 2. 核心设计决策与依据

### 2.1 卡组扁平 + 筛选，不做「学段 → 学科 → 课程」物理目录树

一级入口只有两个：**系统卡片**、**自导入卡片**。学段、学科、课程是卡组上的属性字段，页面用筛选器组合，而不是层层嵌套的文件夹。

原因：

- 在 Anki 中，deck 主要承担**学习边界**（不同的每日上限、新卡顺序、调度选项），知识点本身更适合用标签和搜索表达。把 deck 做成很深的树，会让每个小分支都继承一套配置，复习队列也被切碎。
- 「学段/学科/课程」是**描述维度**，同一个卡组可能同时属于「高中 / 化学 / 高一上」，也可能不绑定具体课程。物理嵌套会把多对多关系强行变成单一路径。
- 扁平卡组 + 属性筛选可以在不迁移数据的前提下增加新维度（例如以后加「教材版本」「考试类型」）。

> 设计参考：Anki Manual 把 deck 描述为学习材料的组织单位，并建议用 tags、搜索和筛选来管理知识点；见 [Getting Started](https://docs.ankiweb.net/getting-started.html) 与 [Deck Options](https://docs.ankiweb.net/deck-options.html)。

### 2.2 内容层与个人调度状态分离

数据分成两组：

- **内容层**：`flashcard_decks`（卡组）、`flashcard_notes`（知识点）、`flashcards`（具体问法）。
- **个人层**：`student_flashcard_states`（每生每卡的调度状态）、`student_deck_subscriptions`（加入的系统卡组）。

这样系统卡组发布新版本时，只改内容行；学生已有的 `card_id` 状态不被覆盖。下架卡组也只改 `status`，不删卡片，历史复习记录和统计仍然可读。

> 设计参考：Anki 的 note/card 分离模型；AnkiHub 的共享卡组更新模式——订阅者拉取内容更新，但本地学习进度独立保存。见 [AnkiHub Docs](https://docs.ankihub.net/)。

### 2.3 Note → Card 两层，保留模板扩展位

一个 note 表示一个知识点，一张 card 表示它的一种问法。当前只有 `basic`（正面/背面）模板，但 `flashcards.template` 字段已经保留，后续可加填空（cloze）、反向卡等而不改表结构。

> 设计参考：Anki Manual 的 Notes & Cards 概念；见 [Getting Started](https://docs.ankiweb.net/getting-started.html)。

### 2.4 稳定 uid、版本号与发布生命周期

- 每张卡有全局唯一的 `uid`，用于跨版本识别同一张卡；卡组有 `version`。
- 系统卡组状态为 `draft → published → archived`：
  - `draft`：教师与管理员可见，学生不可发现；
  - `published`：学生可发现、可加入；
  - `archived`：软下架，不再出现在学生端，但内容和学生进度保留。
- 发布时要求卡组至少有一张卡，并把 `version` 加 1。

> 设计参考：AnkiHub 以 note ID 追踪共享卡片的更新与冲突；软下架而不是物理删除，避免学生进度断链。见 [AnkiHub Docs](https://docs.ankihub.net/)。

### 2.5 两个一级入口，权限不同

| 入口 | 来源 | 学生能做什么 |
|---|---|---|
| 系统卡片 | 教师与管理员维护、`scope='system'` | 复习、暂停、复制到个人卡组；通用卡组可加入/退出，课程卡组随选课自动加入且不能退出；不能编辑或删除 |
| 自导入卡片 | 学生自建、`scope='personal'` | 新建、编辑、删除、导入、复习、暂停 |

系统卡保持只读，避免一个学生的修改影响全年级；需要改写时用「复制到我的卡组」，在个人副本上改。这个边界也解释了删除按钮的行为：删除系统卡会提示改用暂停或复制。

## 3. 数据模型

主要表（完整定义见 [db.py](file:///Users/tongcheng/Documents/Trae-CN/GradeLogy/db.py)）：

| 表 | 作用 | 关键字段 |
|---|---|---|
| `flashcard_decks` | 卡组 | `scope`(system/personal)、`owner_id`、`subject`、`stage`、`course_id`、`status`、`version` |
| `flashcard_notes` | 知识点 | `deck_id`、`front_html`、`back_html`、`tags`、`source`(manual/import/system) |
| `flashcards` | 具体卡片 | `note_id`、`deck_id`、`template`、`content_hash`、`uid`、`position` |
| `student_flashcard_states` | 个人调度状态 | 复合主键 `(student_id, card_id)`，`state`、`step`、`interval_days`、`ease`、`due_at`、`reps`、`lapses`、`suspended` |
| `student_deck_subscriptions` | 加入的系统卡组 | 复合主键 `(student_id, deck_id)` |
| `flashcard_migrations` | 一次性迁移标记 | `name`（当前为 `legacy_v1`） |
| `student_flashcard_reviews` | 复习日志 | 沿用旧表，`card_id` 可指向迁移后的新卡 id |

约束与索引：

- 个人卡组名称在同一学生内唯一：`UNIQUE(owner_id, name) WHERE scope='personal'`。
- 同一卡组内按 `content_hash` 去重；哈希基于最终呈现文本，忽略标签和多余空白，避免同一道题因 HTML 写法不同被重复导入。
- `flashcards.uid` 全局唯一；`idx_fs_due` 支撑按学生和到期时间取队列。

## 4. 学生端行为

入口：导航「我的学习」侧栏或 `/student/cards`。

### 4.1 能看到哪些卡组

- 自己的个人卡组；
- `published` 且满足可见条件的系统卡组：不绑定课程的面向全体学生，绑定课程的只对已选该课程的学生可见；
- `draft` 与 `archived` 系统卡组不出现在发现列表。

### 4.2 加入规则

- **课程卡组自动加入**：系统卡组绑定 `course_id` 且学生已选该课程时，打开页面会自动写入订阅；课程卡组不能手动退出。
- **学科通用卡组手动加入**：不绑定课程的系统卡组，学生点「加入」后才进入队列；点「退出」只删订阅，学习进度保留。
- **未选课不能绕过**：未选该课程的学生既看不到课程卡组，直接调用加入接口也会被拒绝；卡级鉴权同样要求选课，订阅记录不能绕过。
- 未加入的系统卡组只显示卡组卡片本身，不把其中卡片放进今日队列和「全部卡片」表。

### 4.3 今日队列

顺序固定为：

1. 到期的学习中/重学中卡片；
2. 到期的复习卡片；
3. 新卡，不设每日新卡数量上限，学生可以连续学习；到期复习仍排在前面。

暂停的卡片不进入队列。队列中的四个按钮会显示各自的下次间隔提示。

### 4.4 四档评分与状态机

评分：`again`（忘记）、`hard`（困难）、`good`（良好）、`easy`（简单）。状态：`new → learning → review`，复习失败进入 `relearning`。

当前调度是**简化 SM-2**，参数集中在 [utilities/flashcards.py](file:///Users/tongcheng/Documents/Trae-CN/GradeLogy/utilities/flashcards.py)：

- 学习步骤：10 分钟 → 1 天；
- 毕业间隔：良好 3 天、简单 5 天；
- 初始 ease 2.5，下限 1.3；
- 复习失败 ease −0.2，困难 −0.15，简单 +0.15；
- 最长间隔 180 天；间隔 ≥21 天视为成熟卡；
- 连续失误 8 次（`LEECH_LAPSES`）在数据层可作为「难卡」信号，群体统计留待阶段 2。

### 4.5 个人卡操作

- **手动新建**：选择已有个人卡组或新建卡组，填写正面、背面、标签；空内容会被拒绝。
- **编辑**：只允许改自己的个人卡；按 `card_id` 保留调度进度。
- **删除**：只允许删个人卡，同时清理该卡的复习日志和状态；系统卡提示改用暂停或复制。
- **复制系统卡**：复制到指定个人卡组，或按学科落到已有个人卡组；复制后是全新的个人卡，不带原卡进度。
- **暂停/恢复**：只改 `suspended`，保留全部历史。
- **删除个人卡组**：卡组卡片底部的「删除卡组」只对本人个人卡组显示，确认后级联删除组内卡片、复习记录与调度状态，不可撤销；系统卡组仍只支持软删除（下架）。
- **列表预览**：卡片列表的「正面」列与复习卡一样渲染 `$...$` / `$$...$$`，不再显示公式源码；列表内为紧凑排版，块级公式不会撑高行。

### 4.6 导入格式

TSV，三列：`正面 <TAB> 背面 <TAB> 标签`。第一行可以是表头。支持 HTML 排版与 `$...$` LaTeX；导入前统一消毒，`<script>`、事件属性、`javascript:` 链接会被移除。文件必须是 UTF-8（可带 BOM）。

导入结果会提示新增数、重复跳过数和格式问题数；质量提示不阻断导入。

### 4.7 多人学习记录

同一张系统卡片被多个学生复习时，**内容只有一份，记录按学生分开**：

- 每个学生在 `student_flashcard_states` 中最多一行，主键是 `(student_id, card_id)`；暂停、间隔、ease、失误次数互不影响。
- 每次评分在 `student_flashcard_reviews` 写一行，带 `student_id`、前后状态和间隔，作为该学生的复习日志。
- 学生之间看不到彼此的状态或日志；系统卡组更新、下架也不会删除这些记录。
- 管理员的系统卡片页只展示**聚合结果**：参与学生数、状态记录数、累计复习、累计失误、忘记率；卡片表再按卡显示学习人数、新/学/复习分布、到期数、暂停数和忘记率。页面不显示学生姓名，避免把教研统计变成个人监控。

### 4.8 从错题生成建卡建议

错题详情页（作业错题、题库收录、自主录题）提供「错题 → 复习卡片」面板，把一次复盘直接转成个人卡：

1. 先补录当时的答案；没有答案时按钮禁用，接口也会拒绝（`need_answer`）。
2. 点「生成建卡建议」后，系统先在学生可见的系统卡中按标签交集和题干相似度打分（`match_system_cards`），再由 AI 结合题干、答案与错因生成额外候选（`generate_card_suggestions`）。
3. 系统卡显示「系统已有」徽标与所属卡组；AI 候选标注「错因提醒 / 知识点」和置信度，正面、背面、标签可直接在面板内修改。
4. 卡组下拉把「新建卡组「错题卡片」」置顶；没有个人卡组时默认选中它。
5. 点「采用这张卡」写入个人卡组：系统卡复制为新的个人卡（不带原卡进度），AI 候选按编辑后的内容保存；同一卡组内按内容指纹去重，重复采用只提示不重复写入。
6. 点「忽略」只从当前面板移除，不写库。

限制与边界：建卡建议单题每小时最多 3 次、全局每天 10 次；图形过于复杂的题目跳过自动建卡并保留已保存的答案；AI 未配置时只返回系统卡匹配；采用目标必须是本人个人卡组，个人卡仍只有本人可见。

## 5. 管理员端行为

入口：导航「系统管理」→「系统卡片」标签（`/admin/flashcards`）。

| 操作 | 规则 |
|---|---|
| 新建系统卡组 | 初始 `draft`；可填学段、学科、绑定课程、描述；同名系统卡组拒绝 |
| 导入 TSV | 写入选中卡组，`source='system'`，同卡组内按内容哈希去重 |
| 发布 | 至少 1 张卡；`status='published'`，`version+1`；已订阅学生进度不受影响 |
| 下架 | `status='archived'`；不再出现在学生端，内容和进度保留 |
| 学习记录 | 选中卡组后展示聚合指标与逐卡统计，只读，不显示学生身份 |

当前不提供系统卡组的物理删除入口，避免学生复习日志和统计出现悬空引用。确需清理时由运维在备份后处理。

## 6. 可见性与权限矩阵

| 卡组 | 内容所有者 | 学生可见条件 | 可进入队列 | 学生可编辑/删除 |
|---|---|---|---|---|
| 个人卡组 | 学生本人 | `owner_id = 本人` | 是 | 是 |
| 系统卡组（绑定课程） | 系统 | `published` 且已选该课程 | 是（自动加入，不可退出） | 否 |
| 系统卡组（学科通用） | 系统 | `published` | 加入后是 | 否 |
| 系统卡组（草稿/下架） | 系统 | 否 | 否 | 否 |

所有复习、暂停、复制接口都会重新校验 `_student_can_access_card`，不能靠改 URL 绕过。

## 7. 旧数据迁移

旧版 `student_flashcards` 的数据在 `init_db()` 中由 `_migrate_flashcards_to_decks` 迁移，标记为 `legacy_v1`，只执行一次：

- 按「学生 + 学科」建立个人卡组；没有学科时归入「我的导入」；
- 旧卡 id 原样保留到 `flashcards.id`，使 `student_flashcard_reviews.card_id` 的日志不断线；
- 生成对应的 note、card 和初始 state，`source='import'`，`uid='legacy-<id>'`；
- 旧表保留只读，便于回滚。

迁移失败不会写标记，下次启动会重试；已存在的 card id 会跳过，避免重复插入。

## 8. 质量门禁与教研闭环

### 8.1 写卡质量提示

创建、编辑、导入时调用 `lint_card`，只提示不阻断：

- 正面过短（少于 2 字）；
- 正面过长（超过 160 字），建议拆卡；
- 背面过长（超过 1200 字），建议提炼结论、把推导放到解析；
- 正面出现多个问号，提示可能存在多个考点。

### 8.2 理论依据

- **最小信息原则**：一张卡只考一个点，正面尽量短，答案自足。来自 SuperMemo 的 [20 Rules of Formulating Knowledge](https://www.supermemo.com/en/blog/twenty-rules-of-formulating-knowledge)。
- **检索练习与间隔效应**：主动回忆比重复阅读更有效，分散练习优于集中突击。见 Roediger & Karpicke (2006) 与 Cepeda et al. (2006)。
- **有效学习技术综述**：自测（practice testing）和分散练习（distributed practice）被评为高效技术。见 Dunlosky et al. (2013)。

### 8.3 阶段 2 的教研指标

- 卡组级 `again` 率：同一卡组被评「忘记」的比例，用于发现表述不清或过难的卡（已上线，管理员页可见）；
- 逐卡统计：学习人数、新/学/复习分布、到期数、暂停数、累计失误和忘记率（已上线）；
- 难卡（leech）清单：连续失误达到阈值的卡，进入教研复核（待做）；
- 讲次关联：把卡组绑定到讲次，按教学进度释放（待做）；
- 群体统计：按卡组聚合正确率与到期量，教师只看聚合，不看单个学生隐私（基础聚合已上线，班级维度待做）。

## 9. 路线图

| 阶段 | 内容 | 状态 |
|---|---|---|
| 1 | 卡组/笔记/卡片/状态、两个入口、导入、复习、系统卡组发布、旧数据迁移 | 已完成 |
| 2 | 按讲次释放、学段定向可见、群体统计、难卡清单、标签体系；错题答案补录 → 变式题 → 建卡建议 | 部分完成（卡组/卡片级聚合与错题建卡建议已上线；其余待做） |
| 3 | FSRS 参数拟合、期望保留率配置、卡组版本差异对比 | 待做 |

### 已知限制

- `users` 与 `courses` 目前没有学段字段，`stage` 只是卡组属性和筛选条件，还不能做「只对某个学段学生可见」的硬隔离；需要先给课程补学段。
- 课程卡组已经按选课限制可见和加入，但学段维度还没有同样的硬隔离。
- 多学生记录目前只提供卡组/卡片级聚合，不提供按学生明细钻取；这是有意的隐私边界，后续如需个别辅导应由教师按授权流程处理。
- 调度器是简化 SM-2，不是完整 FSRS；阶段 3 再引入参数训练。
- 系统卡组没有物理删除 UI；下架是软删除。个人卡组可由本人在卡组卡片底部删除，删除会连同组内卡片、复习记录与调度状态一起清理。
- 旧表 `student_flashcards` 保留只读，确认无需回滚后再由运维清理。

## 10. 设计与理论参考

### 10.1 产品与实现参考

1. Anki Manual — Getting Started（decks、notes、cards 的基本模型）：<https://docs.ankiweb.net/getting-started.html>
2. Anki Manual — Deck Options（学习步骤、难卡处理）：<https://docs.ankiweb.net/deck-options.html>
3. Anki Manual — FSRS（后续调度升级方向）：<https://docs.ankiweb.net/deck-options.html#fsrs>
4. AnkiHub Docs（共享卡组、订阅更新、note ID 追踪）：<https://docs.ankihub.net/>
5. FSRS 开源实现与参数说明：<https://github.com/open-spaced-repetition/free-spaced-repetition-scheduler>

### 10.2 学习科学依据

6. SuperMemo — Twenty Rules of Formulating Knowledge（最小信息、主动回忆、避免集合）：<https://www.supermemo.com/en/blog/twenty-rules-of-formulating-knowledge>
7. Roediger, H. L., & Karpicke, J. D. (2006). Test-enhanced learning: Taking memory tests improves long-term retention. *Psychological Science*. <https://doi.org/10.1111/j.1467-9280.2006.01693.x>
8. Cepeda, N. J., et al. (2006). Distributed practice in verbal recall tasks: A review and quantitative synthesis. *Psychological Bulletin*. <https://doi.org/10.1037/0033-2909.132.3.354>
9. Dunlosky, J., et al. (2013). Improving students' learning with effective learning techniques. *Psychological Science in the Public Interest*. <https://doi.org/10.1177/1529100612453266>
10. Ye, J., et al. (2022). A Stochastic Shortest Path Algorithm for Optimizing Spaced Repetition Scheduling. *KDD '22*. <https://doi.org/10.1145/3534678.3539081>

### 10.3 决策对照表

| 设计决策 | 主要参考 | 理论依据 |
|---|---|---|
| 卡组扁平、知识点用标签/筛选 | Anki Manual: Decks & Deck Options | deck 是学习边界，不是知识分类树；过深目录会碎片化复习队列 |
| 内容与个人状态分离 | Anki note/card 模型、AnkiHub 订阅更新 | 共享内容更新不应覆盖个人学习历史 |
| 系统卡只读、个人卡可改写 | AnkiHub 共享卡组模式 | 避免单点修改影响群体；个人改写用副本 |
| 发布/下架而非删除 | AnkiHub 更新流程 | 保持 uid 与进度引用稳定，支持回滚 |
| 一张卡一个考点、正面简短 | SuperMemo 20 Rules | 最小信息原则降低干扰、提高检索成功率 |
| 到期优先、新卡不限量 | Anki Deck Options | 先消化到期复习再引入新卡；新卡数量交给学生自主控制，不再被每日上限打断 |
| 四档评分与间隔递增 | SM-2 / Anki 调度 | 根据回忆难度调整下次间隔，利用间隔效应 |
| 阶段 3 引入 FSRS | FSRS 论文与实现 | 用历史复习数据拟合记忆曲线，按期望保留率排程 |

> 说明：上述外部资料用于解释设计方向，不表示系统已经完整实现其全部能力。当前实际行为以代码、路由和回归测试为准。
