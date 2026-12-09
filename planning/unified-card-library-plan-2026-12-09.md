# 学生卡片中心统一方案

> 状态：阶段 A–C 已完成合成验证；阶段 D 错题 AI 判重/缺口建卡已实现；阶段 E 已开始合并切换后的目录入口与 Anki 工具入口；真实数据迁移/发布尚未实施。
> 目标：以学生「我的卡片」为唯一学习入口，统一自建/导入、错题建卡、系统卡组订阅和学习进度；将现有独立公共 Anki 能力并入同一套卡片与复习模型。
> 真实数据库迁移仍须隔离数据对账与批准；阶段 D 的测试使用临时合成数据库和 mock AI，不触发真实 AI。

## 1. 已确认的产品意图

学生卡片使用主流程：

1. 学生在「我的卡片」自我导入或创建个人卡组与卡片。
2. 学生从错题调用智能归纳时，**先检索并查重系统卡片**；优先复用/加入已有卡，只有系统卡未覆盖的知识点才生成新的个人卡片。
3. 学生订阅系统卡组后，在「我的卡片」中得到属于自己的 **逻辑 replica set**：订阅成员关系和学习进度按学生隔离；系统卡正文仍保留唯一规范源；学生要改写时显式复制/分叉到个人卡组。

用户已确认：订阅使用「逻辑副本 + 编辑分叉」，而非为每个学生物理复制一份系统卡片正文。

## 2. 现状与差距

### 旧「系统卡片 / 我的卡片」模型

- 学生入口 `/student/cards`，管理员维护入口 `/admin/flashcards`。
- 自我导入/手动创建个人卡组已经存在。
- 系统卡组加入写入 `student_deck_subscriptions`；学生浏览和复习时读取共享的系统卡片正文，学习状态写在 `(student_id, card_id)` 的 `student_flashcard_states`。因此当前已经是**逻辑订阅 + 每生进度**，不是物理副本。课程卡组自动订阅，通用系统卡组需手动加入。
- 旧系统卡组管理员导入目前按内容哈希只新增/跳过，没有公共 Anki 那种逐卡覆盖/更新流程；实现自动同步前必须补稳定 UID 的修订写入规则。
- 复制系统卡到个人卡组已有显式入口；复制后是新的个人卡，不继承系统卡的进度。当前 `student_cards_copy` 只拷贝正面/背面/标签；合并 Anki 后还须保留卡型、章节、关键词、易错提示与 AI 署名等元数据。
- 错题建卡已先在本地按学科、标签交集、题干二元组相似度查找系统卡，再将候选交给 AI 生成新卡；提示词要求不要重复已有卡，最后只过滤正面完全相同的建议。这不等同于 AI 对语义重复进行明确判定；并且候选范围受当前「学生可见卡」限制。

### 新「公共 Anki 卡片库」模型

- 学生/老师/管理员使用 `/anki`；内容在 `anki_decks` / `anki_cards`，订阅在 `student_anki_subscriptions`，进度在 `student_anki_progress`。
- 它与 `/student/cards` 不共享卡片、订阅或进度表；因此公共 Anki 订阅不会出现在「我的卡片」或「我的学习」中。
- Anki 导入查重/人工确认、署名、关键词/易错提示、TSV/APKG 导出是有价值的现有能力；应迁入统一系统，不能因合并入口而丢失。
- 新 Anki 的订阅仅是收藏，不是学习权限；系统卡组已发布时即使未订阅也能打开学习。它目前没有跨牌组的到期复习总队列。

## 3. 目标架构

### 单一内容源、单一学生学习入口

- 学生主入口只保留「我的卡片」；其中区分「今日复习」「我的个人卡组」「已订阅系统卡组」和「发现系统卡组」。
- `公共 Anki 卡片库`不再成为学生侧平行产品；将其发现、导入、查重、署名及导出能力收敛到统一系统卡组管理/发现流程。迁移期间旧 `/anki` 链接可重定向或保留兼容入口。
- 管理员入口命名为「系统卡组管理」，避免与学生学习入口「我的卡片」并列而像两套重复产品。
- 「我的学习」只放待复习数量、订阅卡组数和「继续复习」快捷入口；卡片详情与调度仍由「我的卡片」负责。

### 逻辑 replica set 与同步规则

- 订阅产生学生-系统卡组 replica membership，可复用/扩展 `student_deck_subscriptions`；不复制规范卡片正文。
- 学生订阅后，系统卡组内当前及之后发布的卡片按稳定 `uid` 出现在该学生卡片集合中；个人调度和复习日志继续按学生与卡片 ID/稳定 UID 隔离。
- 系统更新卡片正文或修订版本时，同 UID 卡保持进度；新增卡加入订阅集合。映射必须基于稳定 UID，不能只靠正面文本哈希。
- 学生改写系统卡时不直接改规范源；「复制到个人卡组」形成个人 fork，可编辑、独立复习。fork 不继承系统卡调度状态，页面须明确显示来源。
- 取消订阅只停止将该系统组纳入活动列表/队列，不删除个人进度或历史；重新订阅恢复原状态。
- 系统卡组下架/课程取消选课时如何处置已有 replica 需明确产品规则。建议禁止新订阅、保留旧关系及进度，在「已归档」区可查看/处理，不物理删除学生记录。

### 错题智能建卡：先判重，再补缺

1. 只检索学生有权发现的已发布系统卡：全局系统卡 + 学生已选课程对应卡组；不得借查重泄露未选课程的私有内容。
2. 本地召回负责缩小候选集（学科、标签、UID/别名、文本相似度）；在这些候选上让 AI 做**语义等价/覆盖范围判断**，返回卡片 ID、覆盖知识点、置信度和理由。不得让模型改写或覆盖系统卡。
3. 有足够匹配时先展示已有系统卡，提供「加入所属卡组」「复制到个人卡组」等明确动作；不为已覆盖内容再生成一张近重复卡。
4. 部分覆盖时只对未覆盖的原子知识点生成个人卡候选；没有匹配时才正常生成。学生确认后写入个人卡组，按统一内容去重。
5. AI 操作由学生显式发起，说明会使用题目/答案/错因并产生模型调用；未配置 AI 时只展示本地召回结果，不能声称已做 AI 语义判重，也不开放缺口生成。
6. **两步显式交互（用户已选择）**：第一步只做语义查重并展示命中/覆盖理由，不生成卡片；完全覆盖时结束在复用入口。部分覆盖或无匹配时，学生再点「生成缺口卡」，第二步只针对未覆盖点生成。
7. 两步以一次性、绑定学生/会话/错题内容指纹的短期 stage token 交接；生成前重读题目、重新校验候选权限和版本，防止跨学生使用、过期重放或编辑后套用旧查重结果。限流按一次「查重工作流」计，生成第二步消费同一个 stage。

### 统一学习进度

- 以现有「我的卡片」调度与今日队列作为默认学生进度模型：新卡、学习中、复习中、暂停、到期时间，以及评分日志都走同一服务。
- 新 Anki 的 `learning/mastered` 与固定 1/7 天计划需要在迁移时映射到统一调度；`student_anki_progress` 不可直接丢弃。建议先做只读映射/计数报告，再经合成库验证迁移；历史日志若无法逐条还原，明确保留原始表作为只读审计。
- 订阅、取消订阅、系统卡版本更新不得重置个人进度；学生 fork 是新的个人卡，按新卡起始状态进入队列。
- 从系统 replica fork 到个人卡时保留 Anki 卡型、章节、关键词、易错提示、知识图谱关联和 AI 署名，但生成新 UID，不复制系统卡的调度状态。

## 4. 数据统一与迁移要求

1. 阶段 A 只读盘点 `flashcard_*` 与 `anki_*` 两套内容、订阅、卡片 UID、进度、重复项和出现在任何页面的入口，生成字段映射与数量/hash 对账。
2. 规范模型提案采用已承载「我的卡片」完整调度的 `flashcard_decks / flashcard_notes / flashcards`；阶段 B 已为其增加承载 Anki 元数据和来源 ID 的扩展字段。真实数据盘点仍需验证该模型与所有现存 Anki 卡组兼容，生产切换前不双写或自动迁移。
3. 为 Anki 卡组/卡片建立稳定源 ID → 统一 UID 的幂等映射；同内容不等于同 UID，避免把不同教学版本/问法错误合并。
4. 将公共 Anki 订阅迁入统一系统卡组 replica membership；将进度迁移到统一 student-card state，逐学生比对订阅数、卡片数、已掌握/需巩固数和下次复习时间。
5. 迁移需可重复、可回滚；备份前后 counts/hashes；验证完毕前保留原表，不删除原 Anki 数据，也不在生产上首轮试迁移。

## 5. 分独立会话推进建议

同一共享数据库写操作必须串行；每个独立会话只做一阶段、通过 handoff 文件交接，不依赖会话记忆。会话图像预算沿用每会话目标 ≤30、35 张停止取图、40 张硬停。

| 阶段 | 任务 | 可交付物 |
|---|---|---|
| A. 现状/迁移盘点 | 只读盘点页面入口、表数据、UID/重复和进度映射；不写库 | 数据/页面清单、迁移对账方案、阻塞项 |
| B. 统一模型与迁移 | 在临时副本实现 idempotent schema/mapping；只做合成与备份副本验证 | 已完成合成迁移适配器和回滚测试；真实计数/hash 对账待隔离副本 |
| C. 订阅 replica 与进度 | 统一订阅/队列/版本更新/取消订阅/个人 fork 行为 | 合成迁移后「我的卡片」可见性与统一评分已验证；公共 Anki 写入路由桥接仍待做 |
| D. AI 查重与错题建卡 | 本地召回 + AI 语义判重 + 未覆盖知识点生成，全部由学生显式确认 | mock 离线测试、隔离合成 AI 端到端记录 |
| E. 统一 UI、导出和旧路由 | 收敛学生入口与管理员系统卡组管理；fork 保留 Anki 元数据并保留旧链接兼容 | 桌面/手机截图、路由兼容测试、帮助文档 |
| F. 上线准备 | 备份/试迁移/回滚演练、发布说明、人工批准 | 可审阅的发布/迁移清单；未批准前不动生产库 |

任何阶段都不并发写同一 DB；禁止直接把两套表物理拼接或清空 `anki_*`。阶段 A 不登录生产、不打印或转发个人学习内容。

## 6. 验收标准

- 学生从唯一的「我的卡片」看见个人卡组与已订阅系统卡组；订阅后立即出现，不需要手工复制或刷新到另一个产品。
- 重复订阅幂等；取消订阅不丢进度；重新订阅能恢复；课程卡组仍受选课权限约束。
- 系统卡使用稳定 UID 同步，内容更新不重置复习进度；个人 fork 与规范系统卡互不覆盖。
- 错题建卡先显示高置信系统卡匹配；确认复用后不额外建重复卡；仅为未覆盖点生成建议；学生明示确认后才写入个人集合。
- 公共 Anki 已有署名、关键词、易错提示、手动查重、JSON/TSV 导入和 APKG/TSV 导出等能力有清晰迁移方案，不丢卡片内容/来源/进度。
- 「我的学习」能看到统一的今日到期/新卡数并一键进入；学生间进度完全隔离。
- 旧路由兼容、隐私权限、AI 调用/费用、数据迁移对账和回滚均通过隔离回归。

## 7. 已确认的同步默认值

用户已确认 replica 使用逻辑副本 + 学生编辑时分叉，并确认自动同步系统更新：新卡自动加入；同 UID 内容更新自动同步且保留学生进度；学生 fork 的个人卡不被覆盖；取消订阅保留进度，重新订阅恢复。

## 8. 阶段 A handoff：只读代码级现状审计

审计日期：2026-12-09。依据当前代码、schema、帮助文档和回归测试；没有打开/查询任何真实或本地教学数据库，没有调用 AI，也没有修改应用代码。运行时 DB 的数量、数据重合率、实际 UID 缺失率尚未审计，不能据代码推断真实数据迁移结果。

### 已核实的数据流

| 用户流程 | 代码级现状 | 主要位置/验证依据 |
|---|---|---|
| 自建/导入个人卡 | 已写入 `flashcard_decks(scope='personal')` / `flashcards`；同一目标卡组按内容哈希去重 | `app.py` 的 `/student/cards/import`、`_store_import_cards`；`tests/test_student_flashcards.py` |
| 错题智能建卡 | 先本地召回学生可见系统卡（学科、标签交集、题干/答案二元组相似），再把候选放进 AI 生成提示词；最终只做正面规范化完全相等过滤。不是 AI 对候选卡做明确语义等价判定 | `utilities/card_suggestions.py`、`app.py` `/student/wrong-question/.../card-suggestions`；`tests/test_student_card_suggestions.py` |
| 系统卡组订阅 | 只写 `(student_id, deck_id)` 订阅关系；卡片正文仍由共享系统卡组提供；状态行按 `(student_id, card_id)` 隔离。课程卡组随选课自动加入，通用系统卡组手动加入 | `app.py` `_sync_course_deck_subscriptions`、`student_cards_deck_join`、`_load_student_cards`；`db.py` `student_deck_subscriptions` / `student_flashcard_states` |
| 系统卡个人改写 | 显式「复制到个人卡组」才建立独立个人卡；复制产生新 UID，不继承系统卡进度 | `app.py` `student_cards_copy`；`docs/flashcards.md` |
| 公共 Anki | 使用另一套 `anki_decks` / `anki_cards`、`student_anki_subscriptions` / `student_anki_progress`；未接入 `/student/cards`、`student_home` 或错题建卡匹配 | `anki_routes.py`、`db.py`；`tests/test_anki_pipeline.py` |

### 影响迁移/实现的差异

- 旧模型 `flashcards.uid` 有全局唯一稳定 ID；新 Anki 卡片有 integer `id`、normalized-front hash 和内容版本签名，但 schema 没有对应的稳定 source UID。**不能仅凭题面哈希合并**不同版本/问法。
- 旧系统模型以 `flashcard_notes` / `flashcards` 分 Note/Card，并使用四档评分、SM-2 风格 `student_flashcard_states` + `student_flashcard_reviews` 日志。
- Anki 模型有 `card_type`、章节、keywords、easy-mistake tip、AI 署名和知识图谱节点；进度只有 `new/learning/mastered`、次数/最近复习/下次复习，不含等价的逐次复习日志。
- 旧系统卡组有 `scope/status/version/course_id`；管理员导入按目标卡组内容哈希新增/跳过，发布会增加 deck version。新 Anki 有版本快照式手工查重、覆盖/跳过和 TSV/APKG 导出能力。统一时必须保留这些能力并定义稳定卡 UID 的新增/编辑更新合同。
- 当前系统卡组 `archived` 后不再出现在学生列表/不可复习，但已有进度行保留；自动同步已订阅内容和下架后的 replica 可见性仍须按已确认的产品默认值具体实现并验收。

### 已有回归覆盖

- `tests/test_student_flashcards.py`：个人导入/去重/编辑进度、系统组订阅/课程自动订阅、课程访问隔离、复习队列与聚合。
- `tests/test_student_card_suggestions.py`：系统卡本地匹配、AI 候选过滤、采用到个人组、限流及访问控制。
- `tests/test_anki_pipeline.py`：新 Anki 导入查重与人工覆盖确认、发布/下架、订阅/进度隔离、取消订阅保留进度、导出。

### 阶段 A2 合成回归结果

- 已运行 `.venv/bin/python scripts/run_tests.py tests/test_student_flashcards.py tests/test_student_card_suggestions.py tests/test_anki_pipeline.py -q`：**74 passed**。
- 测试入口使用临时 `DATA_DIR`，清空 AI API 凭据并关闭自动任务；建卡 AI 路由使用 mock/离线 stub。本次无真实模型调用、无真实教学数据库写入。
- 测试确认旧系统卡订阅是关联共享内容、每生独立状态；新公共 Anki 使用另一套表。新 Anki 的已发布牌组在未订阅前也可学习，订阅仅影响个人收藏状态；取消订阅后进度仍保留。
- 测试确认错题建卡当前是本地匹配候选 + AI 生成候选，不包含 AI 语义判重决策。
- 这组 fixture 验证的是代码行为，不代表现有教学数据的卡片数、重复率或实际迁移量。

### 阻塞项与下一会话接手点

1. **运行时数据盘点未做**：当前工作区没有已确认的隔离教学数据库副本，不能直接查询本机或线上 DB。后续先取得脱敏副本或创建全新合成库，再统计两套卡组/卡片/订阅/进度数量，计算稳定 ID/内容重复关系和可映射记录；不复制生产数据到新环境。
2. **AI 可检索范围已确认**：所有已发布的全局系统卡 + 学生已选课程的课程卡；禁止搜索/发送未选课程卡。只有学生显式点查重时，才将候选系统卡文本与该错题必要字段发送给账号配置的 AI 服务商。
3. **AI 调用/成本已确认**：判重和缺口生成采用两步显式调用；若命中完整覆盖，不发生生成调用。部分覆盖/无匹配时，第二次调用只生成未覆盖知识点。每步显示状态，生成结果仍需学生确认后写入个人卡组。
4. **规范数据模型**：本计划暂建议以旧 `flashcard_*` 学习/调度底座为主，并扩展字段映射公共 Anki 元数据；需先用隔离数据盘点验证迁移映射、对账和回滚，再冻结 canonical schema。

阶段 A 的代码级审计及合成行为基线已经交接。实际现有数据的数量和去重率仍需脱敏隔离副本才能只读核实；当前没有查询任何教学 DB。

## 9. 阶段 B handoff：合成迁移适配器

- `db.py` 为 `flashcard_decks` / `flashcards` 增加 Anki 元数据、`source_anki_*_id` 来源键和源快照 hash；`_migrate_card_library_columns` 对旧 schema 做仅增列的兼容迁移，保留现有卡片和进度。
- 新增 `utilities/card_library_migration.py` 的显式 `migrate_public_anki_to_flashcards(db)`：在 savepoint 内把卡组、卡片元数据、订阅及个人进度映射到旧「我的卡片」模型；旧 Anki 表不删除，迁移不在应用启动时自动运行，`flashcard_migrations` marker 保证只执行一次。
- 映射进度：`learning → learning`、`mastered → review`，复习次数映射到 reps、下次复习时间映射到 due_at；由于新 Anki 没有逐次复习日志，不伪造 `student_flashcard_reviews` 历史，源 `anki_*` 保留供核对。
- **合成验证已完成**：`.venv/bin/python scripts/run_tests.py tests/test_student_flashcards.py tests/test_student_card_suggestions.py tests/test_anki_pipeline.py tests/test_card_library_migration.py -q`，当前 **80 passed**。覆盖增列幂等、卡组/卡片元数据/订阅/进度映射、重复运行不重复写入、坏时间戳整批回滚、迁移后进入「我的卡片」、Anki 内容更新同步保留进度，以及既有两套卡片流程回归。
- 若旧公共 Anki 有复习进度但没有收藏订阅，迁移会为该学生加入相应系统卡组，避免进度被移入统一模型后在「我的卡片」里不可见；该卡组其他卡会以新卡显示。此迁移边界已由用户确认。
- 未访问本地/线上真实 DB、未调用 AI。迁移适配器不在应用启动时运行；它只在隔离切换时显式全量迁移。阶段 C 中，Anki 新导入/覆盖和发布更新会在原事务内同步到已映射的规范卡组，稳定 source ID/hash 用于增量同步；已迁移卡组的学生订阅改写入 `student_deck_subscriptions`，学习入口转到 `/student/cards`。尚未全量迁移时，路由保留旧 Anki 行为。**真实切换前须先核实数据对账与回滚，不得在生产上单独运行一次性迁移。**
- 尚未解决：两套库间现存语义/内容重复需要隔离副本对账；旧「系统卡片」TSV 导入仍只新增/跳过、没有稳定 UID 覆盖更新；公共 Anki 全量切换及学生导航尚未实现。错题 AI 语义判重已在阶段 D 实现，见后文。

下一步进入公共 Anki 路由切换前，先对脱敏隔离副本或明确合成数据执行字段/重复项对账，并设计一次原子 cutover：同步停止旧写入口 → 运行并核对迁移 → 将导入/发布/订阅路由切到唯一规范模型 → 校验后再开放学生入口。保持源表和回滚路径，未获批准前不对实际教学 DB 运行迁移。

## 10. 阶段 C 合成集成检查（回归通过）

- 阶段 B 迁移后的合成系统卡组现在通过现有 `/student/cards` 被发现；显式订阅或迁移恢复的进度成员都能看到卡片。
- 对迁移后的卡提交旧「我的卡片」评分，会写入同一 `student_flashcard_states` 及 `student_flashcard_reviews`，验证 replica 与个人调度可复用。
- 已迁移卡组的 `/anki` 学生列表会显示「加入我的卡片 / 继续学习」；订阅后直达统一卡片页，取消订阅保留状态；`/anki/study` 导向统一复习队列；已迁移卡的迟到旧进度表单不会再写回 `anki_*`。
- 新 Anki 内容增量同步在内容事务内同步到规范卡片，使用来源快照检测变化、保留现有 `card_id`/进度并增加卡组版本；学生订阅/进度仅在全量迁移阶段复制，切换后的取消订阅不会被旧来源行重新添加。
- 未迁移牌组仍保持兼容的旧路径；全量迁移标记未出现前，不启用统一学生入口。
- 前台详细命令 `.venv/bin/python scripts/run_tests.py tests/test_student_flashcards.py tests/test_student_card_suggestions.py tests/test_anki_pipeline.py tests/test_card_library_migration.py -vv`：**80 passed**。
- 这是合成验证，不代表实际教学 DB 已迁移；真实发布前仍需数据量/重复项对账和回滚演练。

阶段 C 当前实现切片：全量迁移标记启用后，公共 Anki 目录显示规范卡组进度；订阅写入旧系统卡的 replica membership 并跳转到 `/student/cards`，复习走统一队列；Anki 导入/覆盖和发布在同一事务中增量同步规范卡片。迁移标记未启用时保持原路径，避免提前生成隐藏的影子卡组。

## 11. 阶段 D 合成实现（AI 两步查重 / 缺口生成）

- 候选范围按已确认权限：已发布的全局系统卡与学生已选课程的系统卡；未选课程卡不会进入本地召回或 AI 提示词。AI 只接收本地召回的最多 8 张候选正文及当前错题必要字段。
- `/student/wrong-question/.../card-suggestions` 现在只做 AI 语义覆盖判定，返回命中卡、覆盖类型/置信度/理由、未覆盖点和短期 stage token；这一步不生成、不写入卡片。完整覆盖不开放第二步。
- 单独的 `/card-suggestions/generate` 仅接受一次性 stage token。token 的哈希绑定学生、服务端登录会话、错题输入指纹、候选快照，15 分钟到期；生成前重新校验错题权限、答案内容、课程可见候选和卡片版本，成功领用后不可重放。限流按查重工作流计数，生成阶段不重复扣额度。
- 系统卡可以加入所属卡组；已加入的卡可复制到个人卡组。缺口候选需学生查看/修改并显式采用后才写入；无 AI 配置时只展示注明“本地召回”的结果，不提供生成入口。
- 合成测试覆盖：全局未订阅卡可进入候选、未选课程隔离、AI ID 校验、无 AI 时仅本地召回、两步分离、完整覆盖不生成、token 会话隔离/一次性消费、错题变化和系统卡版本变化时拒绝旧 stage、限流。回归命令：`.venv/bin/python scripts/run_tests.py tests/test_student_card_suggestions.py tests/test_student_flashcards.py tests/test_anki_pipeline.py tests/test_card_library_migration.py -vv`：**86 passed**。
- 未执行真实模型请求，未访问或迁移任何实际教学数据库。AI 语义召回质量、费用以及隔离数据上的候选召回率仍需后续评估；进入阶段 E 前仍受真实数据对账和正式切换审批约束。

## 12. 阶段 E 第一切片：统一目录入口与兼容工具入口

- `UNIFIED_CARD_LIBRARY_ENTRY` 默认启用后，教师/管理员访问 `/anki` 会回到「系统卡片」管理；学生访问则转到「我的卡片」。角色导航隐藏重复的「公共 Anki 卡片库」入口；无目标的新 Anki 牌组导入改由规范系统卡组管理发起。该入口开关独立于迁移 marker，marker 仍专用于数据映射/增量同步状态。
- 已迁入统一目录的 Anki 来源卡组，在系统卡组详情内集中提供查重导入/覆盖、单卡管理、TSV 和 APKG 导出入口；底层继续复用已有逐卡确认与事务同步流程，旧具体 URL 暂作兼容工具路由。
- Anki 来源卡组隐藏较弱的基础 TSV 导入表单，避免教师误走跳过式导入；普通系统卡组也接入统一 JSON/TSV 丰富导入。
- 管理员对尚未迁移/映射的旧 Anki 卡组可发起带全名、订阅/进度损失确认和审计记录的硬删除；迁移后硬删除被禁止，使用下架以保留统一进度。
- 系统卡组管理页现会展示迁入卡的 Anki 类型、章节、关键词、易错提示和 AI 署名，避免合并后元数据只存在于来源表或旧详情页。
- 合成验证：入口/迁移回归 `.venv/bin/python scripts/run_tests.py tests/test_card_deck_metadata.py tests/test_card_library_migration.py tests/test_anki_pipeline.py -q`：**75 passed**。

### 阶段 E 切片（共 3 个）

1. **统一目录入口与来源卡组工具（已提交）**：按 cutover marker 合并导航；迁移来源卡组可从统一管理页进入原子级工具；展示 Anki 元数据。
2. **丰富导入与跨库查重（首版已实现）**：JSON/TSV 导入统一写规范 `flashcard_*`；候选跨公共 Anki 与规范系统卡；管理员逐卡新增/覆盖/跳过。覆盖规范卡保留 UID、调度状态和复习日志；覆盖 Anki 来源卡同步来源表与规范目录。
3. **单卡管理、导出与旧路由兼容（首版已实现）**：规范卡提供统一单卡编辑及 TSV/APKG 导出；Anki 来源卡由统一管理页链接到保留的来源编辑/导出兼容路由。

- 切片 2 当前能力：Anki 来源卡组继续复用原事务查重覆盖并同步；普通规范系统卡组已接入 JSON/TSV rich importer，跨库候选可人工确认；覆盖规范卡保留卡片 UID、状态与复习日志，覆盖 Anki 来源卡则同步来源表与规范卡。
- 切片 3 当前能力：原生规范卡编辑有乐观锁与跨卡重复确认；Anki 来源卡编辑继续走事务同步兼容页；原生规范卡组与来源卡组都可从统一管理页导出 TSV/APKG。
- 合成验证：`.venv/bin/python scripts/run_tests.py tests/test_card_library_unified_tools.py tests/test_card_deck_import.py tests/test_card_deck_metadata.py tests/test_card_library_migration.py tests/test_anki_pipeline.py tests/test_student_flashcards.py tests/test_student_card_suggestions.py tests/test_student_manual_questions.py tests/test_student_review_assistant.py -q`：**141 passed**。
- 阶段 E 三切片首版已完成，旧 Anki 单卡/导入详情仍保留为兼容工具页；正式数据迁移/切换仍需隔离数据对账与批准。

## 13. 阶段 F 安全准备

| 切片 | 内容 | 状态 |
|---|---|---|
| F1. 只读对账 | 聚合计数、来源 ID/快照映射、订阅/进度覆盖、无效引用与潜在题面重复；报告不含学生身份或卡片正文 | 已实现；只用合成库验证 |
| F2. 备份与回滚演练 | 在临时 SQLite 备份副本执行迁移，核对 post-cutover 报告；另用外层 savepoint 完成迁移后精确回滚 | 合成测试已覆盖；不写真实库 |
| F3. 隔离副本验证与批准 | 对脱敏副本审阅真实 counts/hash、签署备份/恢复/发布清单，人工批准后再切换 | 工具/手册就绪；阻塞：尚无批准的脱敏隔离副本 |

- `utilities/card_library_reconciliation.py` 的 `build_reconciliation_report(db)` 只执行 SELECT，可区分迁移前 `preflight_ready` 与迁移后 `post_cutover_consistent`；快照、引用或映射异常会要求人工复核，不会自动合并重复卡。
- 合成测试验证只读性、SQLite backup 副本迁移、迁移后完整性检查、savepoint 精确回滚及快照篡改检测：`.venv/bin/python scripts/run_tests.py tests/test_card_library_reconciliation.py tests/test_card_library_migration.py -q`：**9 passed**。
- 正式切换/回滚步骤、维护窗口、恢复写入后的回滚限制和签核栏见 [公共 Anki 切换/回滚手册](public-anki-cutover-runbook-2026-12-09.md)。
- 新增 `scripts/card_library_preflight.py`：强制显式确认隔离副本，拒绝当前应用数据目录，以 SQLite 只读/query_only 模式运行并仅输出聚合报告；未在实际教学库运行。
- 当前没有读取或打开任何实际教学数据库，也没有运行正式迁移。F3 仍须等待隔离副本与人工批准。
