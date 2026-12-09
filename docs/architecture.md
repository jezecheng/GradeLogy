# 代码结构与数据流

本文说明 `feat/multi-subject-phase1` 的模块边界。用户操作见[教师流程表](teacher-workflows.md)，配置见[配置参考](configuration.md)，验证见[测试指南](testing.md)。起点为 `d270173`（2026-12-05），原审计缺陷的修复与当前权限合同见[修复记录](documentation-audit-2026-12-05.md)。

## 1. 运行形态与生命周期

- Python 3.12、Flask 3、Jinja2、原生 JavaScript/CSS；SQLite 单库，初始化时启用 WAL。
- 无独立消息队列或图数据库。图谱使用 SQLite 节点/关系表，任务使用内存线程池和数据库操作记录。
- `create_app(overrides)` 创建应用、路由、签名器和队列，并准备目录、日志和密钥；**不迁移数据库，不启动后台线程**。因此导入 `app` 也不是完全无文件系统副作用。
- `GradeLogyRequest` 在解析前应用端点级上传上限，兼容 Flask 3.0/3.1；大包额度不扩大普通请求，工厂实例配置及无长度流均有回归。
- `initialize_app(app, start_workers=False)` 建表/迁移并尝试导入内置图谱，不恢复中断任务，不启动后台服务。
- `initialize_app(app)` 还会恢复/标记中断任务，并启动图谱/考试恢复、自动备份、模型同步和定时批阅。
- 本地入口为 `python app.py`，生产入口为 `wsgi:app`。Docker 使用 **1 worker、8 threads、600 秒 worker timeout**，不能直接增加 worker 数。

用环境变量设置 `DATA_DIR` 时，各路径由 `config.py` 推导。用工厂参数覆盖 `DATA_DIR` 时，测试应同时显式覆盖 `ARCHIVE_DIR`：目前工厂的路径推导清单不包含归档目录。

## 2. 模块索引

| 文件 / 模块 | 主要职责 |
|---|---|
| `app.py` | 应用工厂、请求钩子、课程/作业/考试/图谱/学生/维护路由；仍包含大量业务编排 |
| `wsgi.py` | 正式服务显式初始化入口 |
| `system_bank_routes.py`、`utilities/system_bank.py` | 独立系统题库：ZIP 安全导入、分类树、母题索引与后续学生检索/收录服务 |
| `db.py` | SQLite 连接、Schema、兼容迁移和中断状态处理；外键约束尚未全面启用 |
| `ai_routes.py`、`ai_config.py`、`ai_usage.py`、`model_catalog.py` | AI 设置、连接、模型清单、操作/请求/计价记录 |
| `grading_service.py` | 讲次手动/自动批阅队列、去重、次数限制与周期扫描 |
| `utilities/ai_task_queue.py`、`ai_task_runtime.py` | 通用后台 AI 队列、共享顶层执行锁 |
| `utilities/pdfgrade.py`、`pdfium_runtime.py` | 讲次整页批阅、范围/标签/报告评价、PDFium 渲染锁 |
| `utilities/exam_parse.py`、`exam_images.py`、`exam_analysis.py`、`exam_eta.py` | 考试题目/答案识别、原生或扫描配图、教学分析与耗时预估 |
| `utilities/exam_grading.py` | 试验性考试答卷预处理、分栏/大题框定位、手写识别、评分和报告 |
| `utilities/exam_import.py`、`exam_wrong.py` | 小分表校验、有效学生匹配/建号、逐题来源替换与幂等薄弱点重算 |
| `utilities/exam_export.py`、`exam_package.py`、`exam_ai_history.py` | 试卷 Markdown/HTML/发布快照、考试资料 ZIP 与独立 AI 来源履历 |
| `utilities/knowledge_graph.py`、`kg_text.py` | 资料文字抽取、分块、增量建图、防环和查询 |
| `utilities/kg_transfer.py`、`kg_archive.py`、`kg_dedup.py`、`kg_relevance.py` | 图谱迁移、归档、智能去重和无关性治理 |
| `utilities/cn_taxonomy_import.py`、`kg_seed.py` | 离线 K12 快照转换与首次启动种子导入 |
| `utilities/uploads.py`、`deletion.py`、`sessions.py` | 附件白名单、教学记录删除、会话与恢复后的失效 |
| `utilities/tags.py`、`report.py`、`teacher_views.py` | 标签统计、报告安全渲染、教师待办汇总 |
| `utilities/assistant.py`、`mcp_server.py`、`app.py`（`/mcp`、`/api/exam-drafts/*`） | 按角色工具和正式手册检索；学生学习助手汇总作业 / 考试 / 错题本三类错题并按知识点标签聚类；stdio 与 HTTP `/mcp`（默认关闭，需 `MCP_HTTP_ENABLED=1`）共用工具层，固定教师/管理员身份；另有普通 HTTP 接口 `/api/exam-drafts/*` 供外部系统读写考试包草稿（支持 base64 图片出入、平台异步补全、`GRADELOGY_API_TOKEN` 鉴权）；草稿读写工具通过 `surface=chat` 对网页数字助手隔离，仅 MCP/HTTP 外部客户端可见 |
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

`试卷 PDF → 题干/答案识别 → 配图 → 教学分析 → 题目整理/导出`

成绩可手动录入，另有小分表导入和学生答卷 AI 评分的试验入口。考试使用 `exams.scope_candidates`、`exam_scores` 和 `exam_publications`，**不复用讲次的 `questions/submissions/report_published` 链路**。

- 手动录分保存即学生可见；答卷 AI 评分成功也会写入已录入成绩，没有额外成绩发布开关。
- 试卷发布是资料快照，不能视为成绩发布。学生端当前没有考试逐题批改报告入口。
- `exam_tag_results` 按考试/学生/题号/标签记录来源，重导替换而不累加，并与讲次公开判定合并统计；缺考、待录入及删除撤销对应贡献。学生错题列表仍只查询讲次题目，不把来源统计修复称为考试错题 UI 集成。

### 知识图谱与学习可视化

`上传资料或离线种子 → 节点/前置关系 → 课程关联 → 标签匹配 → 报告归因/横纵分析/薄弱点`

图谱不参与讲次判分。课程雷达和趋势直接查询已发布作业统计；雷达不要求关联图谱。迷你图谱、图谱热力图和薄弱点前置推荐是不同的消费入口，匹配和统计口径也不完全相同，见[图谱说明](knowledge_graph.md)。

### 系统题库（独立资源链路）

`教师/管理员 ZIP 导入 / 单试卷 PDF → 解构与配图 → 人工停留点 → 手动选择母题生成 → 分类/母题索引`

系统题库使用 `system_bank_papers`、`system_bank_questions`、`system_bank_question_tags`，不创建课程考试或讲次批改记录。ZIP 离线导入；`system_bank_workflow.py` 的 PDF 解构复用考试 OCR/配图，但不复用其自动串联分析：结束后持久化为人工核对点，后续仅显式确认并选择的母题入队，一次调用覆盖其全部小问。`bank_deconstruct` / `bank_generate` 独立记录 AI 用量，未知/低信心不假定可靠，保存为待核对建议。`workflow_token` 与版本防旧任务写回，取消/重启不自动再次生成。

教师编辑/生成更新原有母题 ID、标签与难度，保留个人复习状态；首次生成前的结构编辑保留同 key 母题 ID，已有学生收录时拒绝结构性调整。`source_content_hash` 保留来源，`content_hash` 校验当前编辑版本。附件与数据库同次提交，原始 PDF/ZIP 不回写；当前资料 ZIP 只导出公开资料，原始私有 ZIP 仍仅管理员及导入者可读。

学生检索、试卷浏览与选题已开放：题库与校内真题可按学科/标签检索，行首勾选后加入错题本；`source_type='bank'` 与讲次错题共用错题本、答案补录和复习状态。内部检索服务仍按标签/难度返回完整母题。格式、数据表与权限见[系统题库说明](system-question-bank.md)。

### 错题复盘与建卡

`错题 / 自主录题 → 补录当时答案 → 变式题 或 建卡建议（系统卡匹配 + AI 候选）→ 采用写入个人卡组`

建卡建议要求先补录答案；先在学生可见的系统卡中按标签/题干打分（`match_system_cards`），再由模型补充候选（`generate_card_suggestions`）。采用时校验目标卡组属于本人：系统卡复制为新的个人卡且不带原卡进度，AI 候选经 HTML 消毒与 `content_hash` 去重。单题 3 次/小时、全局 10 次/天限流，复杂几何题跳过自动建卡。个人卡组与卡片仅本人可见，删除卡组会级联清理组内卡片、复习记录与调度状态。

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
