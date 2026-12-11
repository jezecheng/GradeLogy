# GradeLogy 项目模块化重构计划

状态：**in progress（阶段 4 待启动）**。阶段 0–3 已完成；后续重构须逐阶段验收。本文件不授权迁移真实数据库、删除历史工具/产物或部署。近期目标是让业务边界可理解、可测试、可逐步替换；不以文件行数或新目录数量作为完成标准。

## 1. 当前基线

只读审查（2026-12-11）得到以下事实：

- `app.py` 约 **16,020 行**，含 **239 个路由处理器**和约 479 个顶层/嵌套函数；至少 25 个函数达到 100 行。
- `db.py` 约 **1,898 行**，`init_db()` 约 489 行，连接、Schema、兼容迁移和中断任务处理放在同一模块。
- 部分路由已拆出，但边界仍不统一：`ai_routes.py`、`system_bank_routes.py`、`student_bank_routes.py` 使用注册器，`anki_routes.py` 使用 Blueprint；主业务路由声明仍集中在 `app.py` 的兼容注册列表中。
- `system_bank_routes.register()`、`ai_routes.register()`、`anki_routes.create_blueprint()` 仍各有较大的嵌套路由注册函数；阶段 1–2 已移除 targeted practice 对 `app.py` 的反向导入和 student-school 对 student-bank 私有 helper 的依赖。领域路由的分批迁移留待阶段 3–5。
- 其他大模块包括 `utilities/assistant.py`（约 2,995 行）、`utilities/system_bank.py`（约 1,776 行）；`tests/test_knowledge_graph.py` 约 3,311 行。模板也有大型单文件和内嵌脚本。
- 重构前完整离线基线为 **1496 passed、172 subtests passed**；阶段 1 后为 **1504**；阶段 2 后为 **1508 passed、172 subtests passed**。每个新切片仍须专项回归。

## 2. 优先风险：针对性练习路径可能静默降级

阶段 1 核对并修复了以下旧路径问题：

1. 原 AI 端点查询 `ai_model_configs`，现在通过应用注入的统一 AI 配置解析器选择课程教师并使用管理员/环境统一配置。
2. 原校内题源与种子查询使用旧 `exam_questions`、`grading_results` 表名；现在读取当前 `exam_publications` 快照与本人已发布作业/自主错题数据，校内答案快照受学生课程可见性限制。
3. 原练习路由反向导入 `app._weak_point_groups`，现在改为显式依赖注入；请求同时核对学生选课与薄弱点所属课程。
4. 新增端到端路由测试，覆盖 AI 用量、限流、公开快照、题目作答、完成/放弃、错题收录与答案快照版本变化边界；去重算法、会话总结参数和放弃状态提交也补了回归。

验收前应以当前公开题库、课程发布表和 `system_ai_settings` / 统一 AI 配置为准，明确其题源与 AI 权限；增加独立应用、合成数据、mock 模型的完整 POST → 组卷 → 作答 → 完成测试。任何表/服务不存在都应显式报错或有被测试的降级状态，不能静默吞掉所有 `Exception`。

## 3. 目标边界

重构后保持 Flask、SQLite 和当前业务 API，不更换数据库、不加微服务、不借机重写学习规则。推荐逐步形成以下职责：

```text
app.py / wsgi.py                 # 向后兼容入口、启动
application/                     # app factory、扩展、路由装配、生命周期
routes/                          # HTTP 参数/响应、认证装饰器、模板渲染
services/                        # 业务策略、状态机、事务边界、队列编排
repositories/ 或 domain/data/    # 复用/复杂查询；不为每条简单 SQL 强加抽象
db.py + migrations/              # 连接/事务入口与有序、可重入的 SQLite 迁移
utilities/                       # 可复用的纯计算、文件/图片、Prompt、格式处理
```

初期可以在现有顶层路径下渐进建立 `routes/`、`services/`，保留 `app.py` 兼容导出。待一组业务迁移并验证后再统一包名，避免第一步让所有 import、测试 mock 与生产启动入口同时失效。

## 4. 分阶段实施与门槛

| 阶段 | 范围 | 验收门槛 |
|---|---|---|
| 0. 流程/依赖盘点 | 导出路由清单；为登录、课程/讲次批阅、考试工作台、系统题库、学生练习、知识图谱、卡片、MCP/外部 API、备份恢复记录调用链、状态、表、权限、失败恢复；分类工具和历史代码 | 有可审阅的 route→service→SQL→模板/任务清单；固定当前 URL、方法、权限、Schema 和全量离线测试基线；不读取生产库、不调用真实模型 |
| 1. 先修 correctness 与测试缺口 | 针对性练习改用当前统一 AI 配置和发布快照；去掉路由对 `app.py` 私有函数的反向导入；原子预留限流名额；AI usage hook 与失败状态入账；完成/放弃按当前错题本和校内考试表写回 | 完成；针对性练习专项 **105 passed**，全量 **1504 passed、172 subtests passed** |
| 2. 应用装配与共享基础 | 抽出 `application.factory`、通用请求类/路由注册器、认证/角色装饰器、CSRF、安全头、错误页、每实例队列和模板扩展；MCP/草稿 API 拆成 Blueprint；学生题库共享过滤器脱离路由私有导入。知识图谱忙碌策略与主业务路由声明仍作为兼容层，随领域垂直迁移 | 完成；独立 app、按 app DB 解析 MCP 身份、create_app 不建目录/密钥文件、会话/CSRF/上传/API 回归通过；全量 **1508 passed、172 subtests passed** |
| 3. 先迁移考试工作台垂直切片 | **完成**：`exam_workbench_routes.py` 适配创建、结构确认、资料审批、传输/发布；`utilities.exam_workspace` 承担签名、答案裁定、状态门控、ZIP 传输/发布与标签同步；后台 AI enrichment 暂留兼容层 | 工作台专项 **180 passed、51 subtests passed**；确认/审批使用状态与快照条件更新，新增过期并发提交回归；已有答案冲突、发布/ref_count、任务恢复与 AI mock 回归通过。阶段后全量 **1509 passed、172 subtests passed**；未改 Schema |
| 4. 迁移讲次批阅与课程/学生学习 | **进行中**：手动批阅/状态轮询拆至 `grading_routes.py` 并复用 `GradingQueue`；人工复核拆至 `submission_review_routes.py` / `utilities/submission_review.py`；报告发布拆至 `report_routes.py` / `utilities/report_publication.py`；讲次标签/难度与范围重置拆至 `lecture_assessment_routes.py` / `utilities/lecture_assessments.py`、`lecture_scope_routes.py` / `utilities/lecture_scope.py`；统一错题本状态、撤回/恢复、答案回忆、订正及旧复习入口和页面/打印路由拆至 `student_wrong_question_routes.py` / `utilities/student_wrong_question_state.py`；已发布作业来源查询与四来源卡片组装拆至 `utilities/homework_wrong_questions.py`、`utilities/student_wrong_question_cards.py`。课程管理端点、变式服务和卡片建议流程仍待迁移 | 批阅/复核专项 **144 passed、20 subtests**；人工复核 **127 passed、3 subtests**；报告发布 **106 passed、3 subtests**；讲次范围联合专项 **132 passed、7 subtests**；学生错题/订正专项 **82 passed、16 subtests**；跨来源卡片/页面/打印专项 **123 passed**。查询权限、来源筛选、答案补录、5 秒撤回与学生可见性回归通过；阶段完整验收仍需覆盖队列 UI、课程管理及剩余学习链路 |
| 5. 迁移系统题库、标签和知识图谱 | 以系统题库、规范标签、图谱为独立 domain；拆分解析、状态机、索引同步和路由；避免 route 模块互相导入私有函数 | 导入/编辑/发布/删除事务与索引对账通过；知识图谱治理的并发/恢复/回滚测试通过；AI mock 和附件权限维持 |
| 6. 数据库迁移整理 | 从 `db.py` 的启动期散落 `ALTER TABLE` 迁移到有序迁移版本；连接与 Schema 分离。仅增加前向、幂等迁移，不删历史列和数据 | 空库、当前正式支持的旧 Schema、备份恢复副本可逐版升级；失败不留下半迁移状态；快照测试和迁移说明齐全 |
| 7. 工具/legacy/文档收尾 | 分类可维护 CLI、历史探针、已退役模块和产物；只对确认无引用且不承担兼容的代码做隔离/删除；同步架构和操作手册 | 每个移除项附静态引用检查、测试和替代入口；不清理 `Papers/`、`outputs/` 或用户数据；`app.py` 只剩装配/兼容入口，或有清晰的剩余理由 |

每一阶段先提交业务切片，再执行专项回归；阶段边界跑完整离线套件、文档链接/锚点、编译与 `git diff --check`。不得通过改变已有断言、删除权限测试或调用真实模型来“通过”验收。

## 5. 工具与 legacy 文件策略

- `test_exam_grading_vlm.py` 是根目录历史手工探针：直接读本机数据库配置并请求外部 VLM，文档已指出它与当前接口/Schema 不兼容。立即标记为不可运行；后续经负责人确认后删除或迁入明确的 `manual/`，需要手工授权、指定配置和样本，绝不能进入默认 pytest。
- `tools/check_system_bank_coverage.py` 是可复用的只读审计 CLI；补好输入校验/输出位置说明后保留，不因“一次只做覆盖检查”而删除。
- `scripts/build_exam_batch.py`、`measure_exam_package.py` 和 `scripts/exam_toolkit/` 是有复用价值的批处理/离线工具；保留 CLI 参数、依赖和输出契约。
- `outputs/`、`Papers/` 和试卷包目录中的脚本/文件属于输入或生成产物，不等同应用源代码。本计划不授权删除、移动或提交这些内容；后续若需治理，先提出保留期和外部存储位置，由用户确认。
- 已退役考试评分辅助模块单独建 legacy 清单，逐个核对 Web、MCP、CLI、测试和备份恢复引用后再处理。不得因当前路由隐藏就假定数据库兼容代码可直接删。

## 6. 风险与非目标

- **行为漂移风险高**：权限散落在装饰器、路由、服务和 SQL 查询中；任何搬迁必须保留角色矩阵和对象归属测试。
- **迁移风险高**：SQLite 手工迁移与历史库格式并存；不使用 destructive migration，不自动清空兼容字段。
- **异步任务风险高**：任务持有 Flask/DB 上下文并跨重启恢复；调整队列时测试连接隔离、幂等写回、版本签名和终止状态。
- **接口兼容风险中高**：模板 `url_for`、MCP、外部 `/api/exam-drafts`、公开课程/题库 URL 同属契约；首期保持路径和响应。
- 不在本计划首期引入 ORM、微服务、事件总线、前端框架或全面重新命名数据库字段。
- 完全结构重构可行，但不是一次性重写；团队规模、发布窗口、受支持旧库范围确认前不承诺日历工期。按当前体量应规划为多个可验收阶段，预计跨数个迭代。

## 7. 当前执行状态

- 阶段 0–3 已完成；阶段 4 正在迁移讲次批阅与课程/学生学习，已抽离批阅、人工复核/发布、讲次评估/范围、错题状态/撤回/答案/订正、错题页/打印适配及跨来源读模型/卡片组装服务，尚不代表整个阶段验收完成。
- 阶段 1–4 当前切片未修改数据库 Schema；所有模型回归均使用 mock，未读取生产数据库。考试工作台 AI enrichment 执行器、KG busy 策略和其余主业务路由声明仍留在兼容层，后续按垂直领域迁移。
- 工作区仍有独立的未提交知识图谱/卡片相关修改及 `Papers/`、`outputs/` 等本地内容；后续阶段必须保持这些边界，不得自动带入重构提交。
