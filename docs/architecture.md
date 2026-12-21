# 代码结构与数据流

本文说明当前模块边界（2026-12-11）。用户操作见[教师流程表](teacher-workflows.md)，考试工作台、答案裁定和标签同步见[考试分析说明](exam-analysis.md)，配置见[配置参考](configuration.md)，验证见[测试指南](testing.md)。2026-12-05 审计是其日期基线的历史记录。

## 1. 运行形态与生命周期

- Python 3.12、Flask 3、Jinja2、原生 JavaScript/CSS；SQLite 单库，初始化时启用 WAL。
- 无独立消息队列或图数据库。图谱使用 SQLite 节点/关系表，任务使用内存线程池和数据库操作记录。
- `create_app(overrides)` 创建 Flask 实例、路由/蓝图、签名器和队列；不建数据目录、不创建密钥文件、不初始化数据库或启动后台线程。
- `GradeLogyRequest` 在解析前应用端点级上传上限，兼容 Flask 3.0/3.1；大包额度不扩大普通请求，工厂实例配置及无长度流均有回归。
- `initialize_app(app, start_workers=False)` 显式准备目录/日志、持久化密钥、建表/迁移并调用图谱种子钩子；当前 `utilities/kg_seed.py` 自动导入开关关闭，因此不导入快照；不恢复中断任务，不启动后台服务。
- `initialize_app(app)` 还会恢复/标记中断任务，并启动图谱/考试恢复、自动备份、模型同步和定时批阅。CN-Math-Taxonomy 仍可手动转换/导入，启动不会替用户灌入。
- 本地入口为 `python app.py`，生产入口为 `wsgi:app`。Docker 使用 **1 worker、8 threads、600 秒 worker timeout**，不能直接增加 worker 数。

用环境变量设置 `DATA_DIR` 时，各路径由 `config.py` 推导。用工厂参数覆盖 `DATA_DIR` 时，测试应同时显式覆盖 `ARCHIVE_DIR`：目前工厂的路径推导清单不包含归档目录。

## 2. 模块索引

| 文件 / 模块 | 主要职责 |
|---|---|
| `application/factory.py`、`application/route_registry.py` | Flask 实例/初始化生命周期和通用延迟路由注册；应用配置、路由策略由兼容入口注入 |
| `application/security.py`、`application/http_errors.py`、`application/queue_setup.py`、`application/template_setup.py` | 通用登录/角色装饰器、CSRF、安全响应头/错误页、每实例任务队列与 Jinja 扩展装配；业务策略由 app 注入 |
| `app.py` | 兼容入口、主业务路由与装配回调；阶段 3–4 核心工作台/教学/学生操作流已迁出，课程/讲次详情聚合、图谱与备份维护留待后续阶段逐步整理 |
| `course_routes.py`、`utilities/course_management.py` | 课程/讲次创建编辑、共同教师、批量选课、退课/删除、容差设置和知识图谱关联；数据库清理复用 `deletion` 服务 |
| `course_export_routes.py`、`utilities/course_export.py` | 课程 ZIP 导出、24 小时保留与所属课程下载校验 |
| `ai_queue_routes.py`、`grading_service.py` | 教师共享 AI 队列概览、取消和历史清理适配；作业自动/手动批阅调度由注入式 `GradingQueue` 承担 |
| `course_analytics_routes.py`、`utilities/course_learning_analytics.py` | 只统计已发布作业的课程正确率趋势查询；趋势计算与SQLite读模型独立于HTTP权限适配 |
| `course_tag_routes.py`、`utilities/course_tag_links.py` | 课程知识点标签与已关联图谱节点的人工绑定/解绑及薄弱点同步；候选节点按当前课程图谱范围限定 |
| `utilities/knowledge_graph_tags.py` | 课程标签名归一、图谱节点模糊匹配、歧义拒绝和人工绑定优先规则 |
| `knowledge_graph_collaboration_routes.py`、`utilities/knowledge_graph_collaboration.py` | 图谱协作教师添加/角色更新/移除；route 仍通过统一 `_kg_graph(..., manage=True)` 做归属与 manage-role 鉴权 |
| `knowledge_graph_admin_routes.py`、`utilities/knowledge_graph_admin.py` | 图谱名称/说明编辑与图谱级联删除；保留临时全局教师编辑策略，删除时先提交图谱关联数据事务，再清理图谱文件目录 |
| `knowledge_graph_edge_routes.py`、`utilities/knowledge_graph_edges.py` | 图谱关系删除与前置关系反转；校验目标图谱边、拒绝成环、合并反向重复边并更新图谱时间戳 |
| `knowledge_graph_transfer_routes.py`、`utilities/kg_transfer.py` | 图谱/完整迁移包导出与新图谱导入 HTTP 适配；负责上传限额、临时文件清理、下载生命周期和图谱访问权限 |
| `knowledge_graph_material_routes.py`、`utilities/knowledge_graph_material_ingest.py` | 图谱资料轮询、上传/删除、单条与批量归档/还原及失败重试；处理扩展名/大小校验、内容去重、抽取落库、失败 chunk 重置和建图入队，查询/存储由 app 注入 |
| `utilities/knowledge_graph_build_runtime.py` | 图谱建图任务的去重入队、AI/图谱全局串行 worker、失败写回、执行槽释放和启动恢复；应用上下文/队列/模型操作通过 app 注入 |
| `knowledge_graph_query_routes.py` | 图谱星图/概念详情与邻居/下钻范围查询；保留图谱访问、链接和编辑能力标记，查询实现通过 service 回调注入 |
| `utilities/knowledge_graph_heatmap.py` | 图谱×课程学习热力图只读统计；仅汇总已发布的判定并保留课程访问/图谱关联校验 |
| `utilities/kg_dedup.py` | 智能去重运行与断点续跑；持有后台任务失败写回、分批应用、首次快照和禁止逆序回滚规则 |
| `knowledge_graph_dedup_routes.py` | 图谱智能去重启动/续跑、建议检查/分批应用/忽略/回滚 HTTP 适配；worker/持久化实现由 kg_dedup 服务承接 |
| `knowledge_graph_relevance_routes.py` | 图谱无关性分析启动/续跑、选择摘除/忽略/回滚 HTTP 适配；为后台 run 写回 operation ID 并恢复失败批次 |
| `knowledge_graph_audit_routes.py` | 图谱体检启动、建议应用/忽略和快照回滚 HTTP 适配；后台失败状态和回滚前后序保护委托服务 |
| `knowledge_graph_cycle_routes.py`、`knowledge_graph_category_routes.py` | 前置环分析与分类重构的启动/应用/丢弃/回滚 HTTP 和后台队列适配；写入运行状态与可恢复快照 |
| `utilities/knowledge_graph_audit_runs.py` | 图谱体检建议应用与回滚；原子保存应用快照，并拒绝逆序回滚已被后续体检覆盖的状态 |
| `utilities/knowledge_graph_relevance_runs.py` | 图谱无关性分析的分批摘除应用与回滚；持久化剩余建议/首次快照并拒绝逆序恢复 |
| `utilities/knowledge_graph_cycle_runs.py` | 前置关系成环修复建议的分批应用/剩余项和回滚快照事务 |
| `utilities/knowledge_graph_category_runs.py` | 图谱分类映射的选择性应用、未选映射留存及快照回滚事务 |
| `mcp_http_routes.py`、`exam_draft_api_routes.py` | 可选 HTTP MCP 与外部试卷草稿 API；通过 Blueprint 注册，身份与数据库连接使用当前 app 上下文 |
| `student_routes_common.py` | 学生系统题库与校内考试路由共享的查询过滤、JSON 请求判断 |
| `exam_workbench_routes.py`、`utilities/exam_workspace.py` | 考试工作台路由适配与创建/确认签名/答案裁定/复核/传输/发布应用服务；AI enrichment 执行器仍由兼容入口注入 |
| `report_routes.py`、`utilities/report_publication.py` | 教师单份报告发布/撤回与讲次批量发布适配及事务服务；学生端仍只依据 `report_published` 展示报告和逐题结果 |
| `submission_review_routes.py`、`utilities/submission_review.py` | 整份人工复核保存及单题复核状态适配/持久化；保留草稿状态、判定汇总、跳过复核清理和已发布结果的弱点同步 |
| `lecture_batch_review_routes.py`、`utilities/lecture_batch_review.py` | 教师按题查看全班作答、批量确认及受限判定更新；把题号和 question ID 同时限定在 URL 指定讲次 |
| `grading_routes.py`、`grading_service.py` | 手动批阅与讲次/提交状态轮询路由适配；后台去重、并发、自动扫描与任务生命周期由注入式 `GradingQueue` 承担 |
| `lecture_assessment_routes.py`、`utilities/lecture_assessments.py` | 讲次题目标签替换和难度人工覆盖；复用当前题目快照校验、标签索引同步与分析锁 |
| `lecture_scope_routes.py`、`utilities/lecture_scope.py` | 讲次题目范围保存；负责选择规范化、后台任务保护、重置确认、派生结果失效及保存后自动批阅入队 |
| `lecture_source_routes.py`、`utilities/lecture_sources.py` | 教师答案 PDF 替换、学生讲义上传与指定页码重提取适配；用任务忙碌锁、重置确认和 generation 防止过期抽取写回 |
| `lecture_tag_routes.py`、`utilities/lecture_tagging.py` | 讲次知识点标签生成入队/状态路由及异步结果写回服务；AI 分析器与队列由 app 注入 |
| `lecture_insight_routes.py` | 讲次横向标签分析和全班作业总结 HTTP/异步适配；模型、提示词和领域统计服务通过 app 回调注入 |
| `student_wrong_question_routes.py`、`utilities/student_wrong_question_state.py` | 学生统一错题本的页面/打印、掌握状态、移出/限时恢复、答案回忆、订正和旧复习入口；保持四类来源归属、答案补录门槛与掌握状态同步 |
| `utilities/homework_wrong_questions.py`、`utilities/student_wrong_question_cards.py` | 已发布作业来源可见性查询与作业/题库/校内真题/自主录题四来源卡片组装；页面 HTTP 适配仍在兼容入口 |
| `student_variant_routes.py`、`utilities/student_wrong_question_variants.py` | 学生错题变式生成、每题/每日限流、结果落库及个人练习题保存；AI 配置/操作记录由 app 注入 |
| `student_card_suggestion_routes.py`、`utilities/card_suggestions.py` | 学生错题建卡两阶段流程：系统卡查重、会话绑定短期 stage、题目/候选指纹校验、缺口生成与个人卡组采用 |
| `wsgi.py` | 正式服务显式初始化入口 |
| `system_bank_routes.py`、`utilities/system_bank.py` | 独立系统题库：ZIP 安全导入、分类树、母题索引与后续学生检索/收录服务 |
| `utilities/system_bank_zip_safety.py`、`utilities/system_bank_errors.py` | 纯 ZIP 路径/容器/manifest 安全预检及共享导入异常；不依赖数据库或模型，`system_bank` 保留旧 helper/错误名兼容入口 |
| `utilities/system_bank_batch_import.py` | 集合导入结果 DTO、累计解压预算、CRC 扫描、内层 ZIP/条目/附件类型预检；遗留预算常量通过 `system_bank` 兼容包装动态注入 |
| `utilities/system_bank_import_coordinator.py` | 单卷/集合 ZIP 分流、全批安全预检、逐卷独立持久化和失败结果汇总；旧 `system_bank.import_zip_package` 注入域解析/存储函数并保留公开契约 |
| `utilities/system_bank_import_storage.py` | 系统题库导入的单卷原子持久化、摘要去重、标签引用同步、附件 staging 改名与失败回滚；由原 `system_bank` 兼容入口注入索引对账 |
| `utilities/system_bank_tag_index.py` | 从已发布系统题目标签关联回填规范 tag ID，并重算引用计数与共现索引；旧 `system_bank._reconcile_tag_index` 委托包装供工作流兼容 |
| `utilities/system_bank_paper_deletion.py` | 管理员整卷删除规则、DB 事务和附件目录隔离/回滚；角色检查、paper 读取与标签对账由 `system_bank` 兼容边界注入 |
| `utilities/system_bank_editing.py` | 试卷元数据/母题编辑事务协调；乐观版本二次校验、忙碌状态门槛、重复摘要拒绝、标签对账和新附件移动回滚均在一个服务操作内完成 |
| `utilities/system_bank_question_deletion.py` | 明确选择母题/小问的删除事务；同步修剪学生选题快照，重算试卷内容版本与题库标签索引，拒绝删空整卷 |
| `db.py` | SQLite 连接、Schema、兼容迁移和中断状态处理；外键约束尚未全面启用 |
| `utilities/schema_migrations.py`、各 `utilities/*_migrations.py` | 有序前向 SQLite 迁移注册表与逐版本 savepoint；v1–v18 覆盖 review 状态、题库/卡库/Anki、AI/考试/KG/tag 字段、legacy 表名及业务 data backfill；兼容性 repair pass 保留旧 helper 入口 |
| `utilities/student_exam_review_migrations.py`、`utilities/anki_migrations.py` | v4 校内考试错题状态 CHECK 表重建、v5 Anki 卡型 CHECK 表重建；兼容入口保留以支持历史工具/测试 |
| `student_exam_routes.py`、`utilities/student_exam_service.py`、`utilities/student_exam_grader.py` | **学生自主模拟考试（Flashcard 逐题计时）** — 选卷（system_bank ready 试卷 / 已发布校内考试）、时间自选、拍照上传答题、✅/❓ 标记；提交后同步批改：选项题本地精确匹配，填空/解答题 LLM 语义批改；verdict ∈ {incorrect, partially_correct, uncertain} 自动进对应来源错题本，并增量累加 student_weak_points（对齐 app.py:1912 作业批阅策略） |
| `utilities/student_exam_migrations.py` | v35+ 学生自主模拟考试三张表：`student_exam_sessions`（会话主表：paper_source/status/time_limit/time_used）、`student_exam_answers`（逐题作答：answer_text/answer_images_json/status）、`student_exam_gradings`（逐题批改：status/verdict/confidence/feedback/matched/missed/possible_error/tags） |
| `utilities/flashcard_migrations.py` | v9 卡库 additive 列、v10 旧调度状态 backfill、v11 legacy 卡片迁入共享卡组；保留原卡片 ID/复习进度，db.py helper 保留兼容委托 |
| `utilities/knowledge_graph_schema_migrations.py` | v12 图谱资料/分块/审计/去重运行态 additive 字段与 ETA 表/索引 |
| `utilities/legacy_schema_migrations.py` | v13 在 current SCHEMA DDL 前规范化旧 `homeworks` 表名与 `submissions.homework_id`，保留行 ID/内容 |
| `utilities/legacy_additive_migrations.py` | v14 为 submissions/lectures/courses/users/weak points/API keys 补齐旧 additive 列并回填弱点来源讲次 |
| `utilities/assessment_schema_migrations.py` | v7/v8 分数/题目字段；v15 考试工作台 additive 列及旧 scope JSON 的嵌套 `ai_marks` backfill |
| `utilities/prompt_schema_migrations.py` | v16 移除旧 prompt kind CHECK，重建时保留行、ID、索引、触发器和自增序列 |
| `utilities/tag_schema_migrations.py`、`utilities/legacy_data_migrations.py` | v17 tag catalog/source-link 表列与索引；v18 一次性迁移课程教师关联及旧 AI settings 到 API key 表 |
| `tools/check_system_bank_coverage.py` | 只读题库覆盖率审计 CLI；先校验输入 Schema，HTML 报告转义并原子写出，不调用模型 |
| `ai_routes.py`、`ai_config.py`、`ai_usage.py`、`model_catalog.py` | AI 设置、连接、模型清单、操作/请求/计价记录 |
| `grading_service.py` | 讲次手动/自动批阅队列、去重、次数限制与周期扫描 |
| `utilities/ai_task_queue.py`、`ai_task_runtime.py` | 通用后台 AI 队列、共享顶层执行锁 |
| `utilities/pdfgrade.py`、`pdfium_runtime.py` | 讲次整页批阅、范围/标签/报告评价、PDFium 渲染锁 |
| `utilities/exam_parse.py`、`exam_images.py`、`exam_analysis.py`、`exam_eta.py` | 考试题目/答案识别、原生或扫描配图、单题/母题批量教学分析与耗时预估；prompt 选择和标签规范化见[考试分析说明](exam-analysis.md) |
| `scripts/exam_toolkit/`、`scripts/build_exam_batch.py` | 离线 PDF/DOCX 盘点、按需页面渲染、裁剪/参考作图与单卷/集合 ZIP 机械处理；不承担 AI 识题/解题，也不属于 Web 运行时 |
| `utilities/exam_grading.py`、`exam_report.py` | 退役评分管线/报告代码；评分 prompt 目录仍读取历史定义，报告模块目前仅有离线回归引用，进一步清理见 [legacy inventory](../planning/legacy-exam-grading-inventory-2026-12-11.md) |
| `utilities/exam_wrong.py`、`exam_import.py`、`tags.py` | 旧逐题分数 helper 与删除清理兼容；`app.py` 删除考试时仍调用历史错题清理，不能按退役路由直接删除 |
| `utilities/exam_export.py`、`exam_package.py`、`exam_ai_history.py` | 试卷 Markdown/HTML/发布快照、考试资料 ZIP 与独立 AI 来源履历 |
| `utilities/knowledge_graph.py`、`kg_text.py` | 资料文字抽取、分块、增量建图、防环和查询 |
| `utilities/kg_transfer.py`、`kg_archive.py`、`kg_dedup.py`、`kg_relevance.py` | 图谱迁移、归档、智能去重和无关性治理 |
| `utilities/cn_taxonomy_import.py`、`kg_seed.py` | 离线 K12 快照转换；自动种子导入开关当前关闭，默认启动不导入 |
| `utilities/uploads.py`、`deletion.py`、`sessions.py` | 附件白名单、教学记录删除、会话与恢复后的失效 |
| `utilities/tags.py`、`report.py`、`teacher_views.py` | 标签聚合、中心标签登记/引用计数/共现统计，报告安全渲染、教师待办汇总 |
| `utilities/assistant.py`、`mcp_server.py`、`mcp_http_routes.py`、`exam_draft_api_routes.py` | 按角色工具和正式手册检索；学生学习助手汇总作业 / 考试 / 错题本三类错题并按知识点标签聚类；stdio 与 HTTP `/mcp`（默认关闭，需 `MCP_HTTP_ENABLED=1`）共用工具层，固定教师/管理员身份；另有 `/api/exam-drafts/*` 外部草稿 API；网页数字助手不暴露外部草稿读写工具 |
| `utilities/ai_debug.py`、`logview.py` | 模型载荷安全副本、调试包、分类日志读取 |
| `utilities/flashcards.py`、`card_suggestions.py`、`variant_service.py`、`student_manual_questions.py` | 卡组/卡片模型与 TSV 消毒、错题答案补录、AI 变式题与建卡建议（系统卡匹配、候选生成、限流与内容去重） |
| `templates/`、`static/`、`tests/` | 页面、交互及隔离回归测试 |

备份、恢复和初始化向导的主要实现仍在 `app.py`，不能误把只有大小格式化函数的 `utilities/storage.py` 当成完整备份服务。

## 3. 教学与资源数据流

### 讲次作业

`教师版答案 → 题目清单 → 保存范围 → 学生提交 → AI 批阅 → 人工复核或明确跳过 → 生成报告 → 手动发布`

- 学生完整页面与教师版所选页一起发送给多模态模型，不提前切题。逐题结果写入 `questions`，讲次报告/发布状态写入 `submissions`。
- 标签不影响手动批阅准入；自动批阅额外要求当前范围的标签成功生成。
- 学生逐题结果、报告、错题本与作业薄弱点统一由 `report_published` 控制。单份报告页和讲次批量发布入口都写入同一个状态。

### 考试

`工作台 PDF/ZIP → 识别/配图/题目整理 → 传输到课程 → 已选课学生自主勾选`

普通课程考试仅管理试卷关联；整理与 AI 队列只接受工作台。成绩录入、小分表、学生答卷批改与考试报告的 HTTP 和助手/MCP 入口退役。历史 `exam_scores`、`exam_tag_results`、报告和附件保留，但不进入当前学习统计；个人笔记保留，不自动清库。

课程材料使用 `exams.scope_candidates` 和 `exam_publications`，个人勾选使用独立收录表，不写学生判定。`self` 快照不公开参考答案、解析或评分点，不复用讲次的 `questions/submissions/report_published` 链路。AI 连接及参数由管理员存入 `system_ai_settings`，环境 Key 接管整套连接；发起人与用量归属不变。

### 统一标签存储

`tags` 是跨题目来源的标签主表，按标签文本唯一登记，并保存分类与 `ref_count`；`question_tags` 关联讲次/考试题目，`system_bank_question_tags` 关联系统题库母题/小问。AI 生成、人工编辑和来源删除都通过同步逻辑更新引用计数；计数归零的主表记录保留，不物理删除。`tag_cooccurrence` 记录标签共现，代码提供 Lift/PMI 查询帮助函数；这些共现值不是判分依据，也不代表已上线的自动出题或因果推荐。实现细节见[考试分析与标签同步](exam-analysis.md)。

### 知识图谱与学习可视化

`上传资料或手动导入图谱 → 节点/前置关系 → 课程关联 → 标签匹配 → 报告归因/横纵分析/薄弱点`

图谱不参与讲次判分。课程雷达和趋势直接查询已发布作业统计；雷达不要求关联图谱。迷你图谱、图谱热力图和薄弱点前置推荐是不同的消费入口，匹配和统计口径也不完全相同，见[图谱说明](knowledge_graph.md)。

### 系统题库（独立资源链路）

`教师/管理员 ZIP 导入 / 单试卷 PDF → 解构与配图 → 人工停留点 → 手动选择母题生成 → 分类/母题索引`

系统题库使用 `system_bank_papers`、`system_bank_questions`、`system_bank_question_tags`，不创建课程考试或讲次批改记录。ZIP 离线导入；`system_bank_workflow.py` 的 PDF 解构复用考试 OCR/配图，但不复用其自动串联分析：结束后持久化为人工核对点，后续仅显式确认并选择的母题入队，一次调用覆盖其全部小问。`bank_deconstruct` / `bank_generate` 独立记录 AI 用量，未知/低信心不假定可靠，保存为待核对建议。`workflow_token` 与版本防旧任务写回，取消/重启不自动再次生成。

教师编辑/生成更新原有母题 ID、标签与难度，保留个人复习状态；首次生成前的结构编辑保留同 key 母题 ID，已有学生收录时拒绝结构性调整。`source_content_hash` 保留来源，`content_hash` 校验当前编辑版本。附件与数据库同次提交，原始 PDF/ZIP 不回写；当前资料 ZIP 只导出公开资料，原始私有 ZIP 仍仅管理员及导入者可读。

学生检索、试卷浏览与选题已开放：题库与校内真题可按学科/标签检索，行首勾选后加入错题本；`source_type='bank'` 与讲次错题共用错题本、答案补录和复习状态。内部检索服务仍按标签/难度返回完整母题。格式、数据表与权限见[系统题库说明](system-question-bank.md)。

### 错题复盘与建卡

`错题 / 自主录题 → 补录当时答案 → 变式题 或 建卡建议（系统卡匹配 + AI 候选）→ 采用写入个人卡组`

薄弱点针对性练习是独立的自测会话：从学生本人课程可见的系统题库和含答案的已发布校内试卷快照按标签抽题；英语且本人有已发布作业错题或自主错题题干时可再生成 AI 变式。自我判定不回写教师批改；完成时只把题库/校内来源的错题加入各自个人错题本，放弃不收录。

建卡建议要求先补录答案；先在学生可见的系统卡中按标签/题干打分（`match_system_cards`），再由模型补充候选（`generate_card_suggestions`）。采用时校验目标卡组属于本人：系统卡复制为新的个人卡且不带原卡进度，AI 候选经 HTML 消毒与 `content_hash` 去重。单题 3 次/小时、全局 10 次/天限流，复杂几何题跳过自动建卡。个人卡组与卡片仅本人可见，删除卡组会级联清理组内卡片、复习记录与调度状态。

### 学生自主模拟考试（Flashcard 逐题计时）

```
选卷（/student/exams）  →  启动（POST /student/exams/start，自选时间）
       ↓
Flashcard 会话（/student/exams/sessions/<id>）
  - 服务端 time_used_seconds 为真实计时基准，前端倒计时仅展示
  - 暂停/恢复：pause/resume；刷新自动 pause（sendBeacon）
  - 每题：文本答案 / 拍照上传（10 张/题，uploads/student_exam/{sid}/q{idx}/）
  - 标记：✅ reviewed / ❓ uncertain
       ↓
交卷 → 同步自动批改（grade_exam_session）
  - 选项题（A/B/C/D）：本地精确匹配，零成本
  - 填空/解答题：LLM 语义批改（意义相同即判对）
  - verdict ∈ {correct, partially_correct, incorrect, uncertain}
       ↓
verdict ≠ correct → 错题本：
  - system_bank 来源 → student_bank_question_reviews
  - school_exam 来源 → student_exam_question_reviews
  - 学生标 ❓ 的题即使 AI skipped 也进错题本
       ↓
薄弱点增量累加（与 app.py:1912 作业批阅策略对齐）：
  correct  → right_count+1, total_count+1, right_streak+1
  wrong    → wrong_count+1, total_count+1, right_streak=0
  partial  → partial_count+1, total_count+1, right_streak=0
  uncertain→ total_count+1
```

三张表：`student_exam_sessions`（会话）、`student_exam_answers`（逐题作答）、`student_exam_gradings`（逐题批改）。批改不消耗 `ai_operations` 队列，同步直连 `llm.chat_completion`；无 provider 时自动跳过不崩。选卷来源严格校验：`system_bank` 试卷必须 `workflow_status='ready'`，`school_exam` 必须学生已选课程且 `exams.pushed_at!=''`。

### 学生操作日志与助手调用

学生已登录后的每次请求由 `_access_log` 交给 `utilities/activity_log.py` 写入 `student_activity_logs`：记录动作名、请求方法/路径、状态码、耗时、来源页、IP/UA、业务对象 ID（课程/讲次/考试/提交/题目）以及白名单表单与查询参数。静态资源、会话轮询、页面内附件渲染和数字助手请求不记通用行，避免噪声；密码等非白名单字段直接跳过，学生自填正文只记录长度。

数字助手 `/assistant/chat` 单独记录真实调用：`assistant.reply` 通过 `usage_hook` 汇总每轮模型的输入/输出 Token 与耗时，`tool_calls_json` 保留工具名、参数、结果状态、结果长度/摘要和单次工具耗时，`round_count` 记录工具轮次。学生明细写入 `student_activity_logs`；所有角色同时写一条 `gradelogy.user` 摘要日志。助手调用不写 `ai_usage` 表，也不计入教师 AI 用量页。

## 4. 队列、并行与失败状态

讲次批阅、通用 AI 任务、图谱建图共享进程级 `AI_EXECUTION_LOCK`，同一时刻只允许一个**顶层后台任务**执行。`GRADING_CONCURRENCY` / `AI_TASK_CONCURRENCY` 调整线程池，不等于同时运行多份顶层 AI 任务。

锁不意味着所有 HTTP 请求串行：考试题目分析、答卷框内识别、图谱去重等任务内部仍可能并行；数字助手、测试连接等前台请求也不统一使用该锁。PDFium 另有独立资源锁。

`ai_operations` 记录业务任务，`ai_usage_events` 记录每次尝试。考试答卷先预留 queued，再启动 worker，跨教师也不能重复入队；快速完成不再被写回 queued。结果与成功状态在同一连接提交，失败回滚新成绩并标失败，原分数保留；排队/运行期间禁止重传，执行前重新检查学生/答卷归属。

## 5. 权限与文件边界

- 写请求须有会话 CSRF token（表单 `_csrf` 或 `X-CSRF-Token`）。签名对象 ID 只防篡改，不替代资源归属检查；考试不少路由仍使用整数 ID。
- 当前教学权限为教师全局/学生本人数据，保持 `TEMPORARY_GLOBAL_TEACHER_ACCESS=1`；未来改教师课程隔离才设 `0`。现有管理员运维和个人凭据保护保留。
- `/files/<path>` 对原件、PDF 元信息和逐页预览统一检查白名单。学生不能直接下载教师版答案或考试附件；订正图只对本人及管理员开放。
- 试卷 HTML/MD 共用授权，学生只读所选课程的学生资料，匿名拒绝；热力图只给教师/管理员。批量复核即使教师全局，也只能更新请求讲次/题号的记录。学生报告、错题/订正统一检查本人和选课关系。
- 备份恢复撤销旧登录，但数据库/附件切换与运行中任务排空尚非完整原子恢复；维护时先停止教学写入和后台任务。
