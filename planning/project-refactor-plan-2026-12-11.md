# GradeLogy 项目模块化重构计划

状态：**阶段 0–7 完成（offline validation；阶段 0–6 已推送）**。阶段 6 建立有序、幂等的 SQLite 迁移注册表并收纳历史 Schema/data migration；阶段 7 收尾工具/legacy 文档与安全边界。仅在隔离数据库验证前向迁移，不连接/修改生产库，不删除历史列或数据。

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
| 4. 迁移讲次批阅与课程/学生学习 | **完成（offline validation）**：七个切片均建立 route/service 边界，覆盖课程/讲次管理、讲次准备、教师队列、人工/批量复核、报告发布、统一错题本及变式/卡片/组卷；course/lecture 页面聚合和部分备份/运维继续作为兼容视图入口，course tag-link/KG 归入阶段 5 | 全量 **1512 passed、172 subtests passed**；课程/讲次、答案源/范围、标签/总结、批阅队列、跨来源错题、变式/卡片、报告权限专项回归通过；无 Schema 变更、无真实 AI/生产库调用 |
| 5. 迁移系统题库、标签和知识图谱 | **完成（offline validation）**：课程标签/图谱 matcher、题库导入与解析状态机、题目/试卷编辑发布删除、规范标签目录和历史索引、图谱协作/关联/节点边治理、图谱资料构建/查询/恢复、去重/审计/归档及迁移包均具备 route/service 边界，原 URL/权限/事务/状态保持兼容 | 系统题库导入/标签索引 **296 passed**；导入/编辑/选题删除 **256 passed**；整卷删除 **124 passed**；KG 完整路由/治理 **135 passed、3 subtests passed**；课程热力图 **132 passed、3 subtests passed**；阶段全量 **1522 passed、172 subtests passed**；无 Schema 变更、无真实 AI/生产库调用 |
| 6. 数据库迁移整理 | **完成（offline validation）**：v1–v18 有序收纳旧 Schema/data migration；`db.py` 不再含散落 `ALTER TABLE` 或 tag schema DDL；v13 在当前 DDL 前预处理旧表名，v16 保留 prompts 行/索引/触发器/序列，v17 修复 tag 表/列/索引，v18 一次性导入旧教师关联与 AI 配置。兼容 helper 保留 | Registry/repair/rollback/legacy restore-copy **14 passed**；全量隔离测试 **1536 passed、172 subtests passed**；未触生产数据库，备份副本升级后原备份保持不变 |
| 7. 工具/legacy/文档收尾 | **完成（offline validation）**：禁用旧 VLM 探针 CLI；盘点退役评分/成绩 helper 的实际引用和保留理由；加固只读 coverage CLI、修正 synthetic package measurement Schema，并补充报告路径说明。未擅自移动/删除 legacy source 或任务产物 | CLI/批处理专项 **52 passed**；坏库/缺表/缺列、只读、输出冲突、HTML escaping、零真实模型调用和 probe guard 通过；legacy inventory 标出需负责人决定的事项；未改动 `Papers/`、`outputs/` 或用户数据 |

每一阶段先提交业务切片，再执行专项回归；阶段边界跑完整离线套件、文档链接/锚点、编译与 `git diff --check`。不得通过改变已有断言、删除权限测试或调用真实模型来“通过”验收。

### 阶段 4 的七个可独立验收切片

1. 课程与讲次管理（基础 CRUD、教师/学生成员及课程归属；基础创建/编辑、共同教师、批量选课、退课及课程删除路由已迁移）。
2. 讲次准备（教师答案/学生讲义、题目范围快照、标签/难度与派生结果重置；附件/页码和 AI 分析 HTTP 适配已迁移）。
3. 批阅队列（手动/自动触发、后台状态、教师队列页与取消；HTTP 适配已迁移）。
4. 人工复核（逐题保存、批量判定/确认及公开前门槛；两种复核路由均已迁移）。
5. 报告生成与发布（单份/批量发布、撤回和学生可见性）。
6. 统一错题本（四类题源、回忆、掌握、撤回/订正及组卷；组卷配置/预览 HTTP 适配已迁移）。
7. 变式与卡片建议（配额、模型操作、候选快照和个人卡组写入）。

共享题目快照、来源可审计性和学生端只读发布策略贯穿以上切片，不另计一个垂直切片；一个切片可分成多个小步本地提交。

### 阶段 5 的七个可独立验收切片

1. **完成**：系统题库 ZIP/PDF 导入、容器/集合预检、单卷/批量幂等导入、中断状态恢复与重试。
2. **完成**：试卷/题目编辑、母题/小问及整卷删除、发布工作流与索引事务对账。
3. **完成**：规范标签目录、别名归一、引用计数和历史索引核对。
4. **完成**：标签—课程/知识图谱节点匹配与教师人工绑定。
5. **完成**：知识图谱成员权限、课程关联和节点/边治理。
6. **完成**：图谱资料摄取/构建/查询、失败恢复和重试。
7. **完成**：去重/相关性审计、归档及图谱/题库迁移包导入导出。

题源可见性、附件权限、事务一致性和 AI mock 是贯穿七个切片的验收门槛，不另计切片。七片及全量离线验收均已通过；阶段切片仅本地提交，待阶段结束后统一推送一次。

### 阶段 6 的六个迁移验收切片

1. **完成**：版本登记表、逐版本 savepoint、review state additive 与兼容入口。
2. **完成**：system-bank additive/CHECK migration；保留既有 ID、摘要、附件和子表引用。
3. **完成**：CHECK 表重建覆盖 system-bank PDF、考试 review、Anki card type 与 prompts；验证数据、自定义索引/触发器/序列保留和 rollback。
4. **完成**：Anki/卡片旧 Schema 迁移（v5、v9–v11）；ID、复习进度、附件和自定义对象保留。
5. **完成**：AI diagnostics、考试/题目/工作台 JSON、KG recovery、tag schema 与核心 additive/backfill 纳入 v6–v8、v12、v14–v18。
6. **完成**：v13 在 SCHEMA DDL 前处理旧 homework 命名；从隔离 SQLite 备份副本升级并重复启动，验证副本数据/顺序版本和原备份不变。

各迁移仅前向、幂等；每个版本使用独立事务/savepoint，失败不得留下半迁移；不删旧列/数据、不在测试外打开正式数据库。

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

- 阶段 0–6 已通过离线验收并推送；阶段 6 的 v1–v18 已合并推送。未在 `db.py` 留散落 `ALTER TABLE`。工作区其他用户修改和 Papers/、outputs/ 产物保持不变。
- 阶段 7 已完成并通过离线验收；危险手工探针入口已禁用，coverage CLI 只读/输入输出校验已补，待 owner 决定的 legacy 项目保留并记录。阶段 7 变更仅本地，未推送。
- 阶段 7 全量 **1541 passed、172 subtests passed**；legacy inventory 和 CLI 操作说明已更新。
- 阶段 1–5 当前切片未修改数据库 Schema；所有模型回归均使用 mock，未读取生产数据库。考试工作台 AI enrichment 执行器、KG busy 策略和其余主业务路由声明仍按后续边界治理。
- 工作区仍有独立的未提交知识图谱/卡片相关修改及 `Papers/`、`outputs/` 等本地内容；后续阶段必须保持这些边界，不得自动带入重构提交。
