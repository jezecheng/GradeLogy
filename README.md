<p align="center">
  <img src="static/gradelogy-logo.png" alt="GradeLogy · Smart Grading & Logic" width="480">
</p>

# GradeLogy — 作业管理与 AI 批改平台

面向老师、学生与教务管理者的轻量级教学系统，按「课程 → 讲次 / 考试」组织内容。讲次即一次作业：老师上传教师版标准答案 PDF、生成题目清单并保存范围，学生上传手写作答，系统把学生完整页面与所选答案页交给多模态模型批阅；教师复核后生成并发布报告。考试独立支持试卷识别、题目分析、手动录分与资料导出，另有小分表导入和答卷 AI 评分的试验入口。当前课程界面提供 9 个常用学科及对应提示词，知识图谱种子覆盖 11 学科，二者不等同。

> **当前状态（2026-12-05）**：原审计用例已修复/按新权限合同调整，采用**教师全局、学生只访问本人相关教学数据**。专项回归不再使用 xfail；完整验证及剩余模型质量/工程验收边界见[审计与修复记录](docs/documentation-audit-2026-12-05.md)。

Flask + SQLite 单体，无前端应用框架，无独立数据库或队列服务依赖（AI 功能需要外部模型接口），适合个人教师或小型机构自建部署。

## 项目亮点：不止 AI 批改

AI 批改是入口，GradeLogy 更重要的价值是把批改结果变成可追溯、可协作、可运营的教学数据：

| 延展能力 | 说明 |
| --- | --- |
| **学科知识图谱** | 教材 / 考纲 / 讲义自动沉淀为概念与前置关系；所有教师可浏览并关联到有权限的课程，图谱编辑仍按协作权限控制。支持防环、体检、治理建议和运营指标。内置 11 学科 K12 知识图谱（[cn-math-taxonomy](#第三方知识图谱集成)）。 |
| **根因分析底座** | 知识点标签的横向 / 纵向分析与图谱前置关系结合，目标是从「这题错了」走到「哪个前置概念没掌握」。 |
| **全角色数字助手** | 管理员、老师、学生有各自的只读助手与工具；老师课程数据范围受 `TEMPORARY_GLOBAL_TEACHER_ACCESS` 控制（默认开启全局访问，生产隔离部署应设为 `0`）。 |
| **MCP 工具集** | 内置 17 个教师工具、7 个系统题库工具和管理员工具，可查询课程、讲次、成绩、批阅状态、AI 用量、操作手册、试卷与试题；题库另含 `review_bank_answer`（记录答案核对并可选写回）与 `list_bank_answer_reviews` 两个写/审阅工具，供外部 AI 核对或补齐答案；核对时会按模型自动给母题与整卷打上 AI 厂商/模型标记。服务用固定教师或管理员账号启动。 |
| **可运维的单体** | 每日自动备份、整站导出恢复、一致性检查、日志轮转、Docker 部署，数据与附件同源迁移。 |

知识图谱的设计取舍、当前进度与后续路线见 [知识图谱模块说明](docs/knowledge_graph.md)。代码与数据流见[架构说明](docs/architecture.md)，部署参数见[配置参考](docs/configuration.md)，完整验证见[测试指南](docs/testing.md)。

## 开发与二次开发

本项目使用 [OpenCode](https://opencode.ai/)、字节跳动 [Trae](https://www.trae.cn/) 和 [Codex](https://openai.com/index/codex/) 等 AI 编程工具协同开发完成。开发过程中使用了以下大模型辅助：

| 模型 | 用途 |
|------|------|
| DeepSeek V4.1 | 多模态批改、知识图谱抽取 |
| Claude Opus 4.5 | 代码架构设计、复杂逻辑实现 |
| Luna 6 | 前端 UI 优化、响应式适配 |
| Sol 6.1 | 文档生成、代码审阅 |

欢迎 Fork 后继续增强；使用 AI 编程工具接手时，可参考[开发与维护指南](docs/ai-development.md)。完整文档入口是[文档索引](docs/README.md)。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
sh run-local.sh
# 另开终端运行离线完整套件（包含 unittest 和 pytest 用例）
.venv/bin/python scripts/run_tests.py -q -ra
```

本地脚本仅监听 `127.0.0.1:5000`，数据默认放 `data/local/`。测试不使用该目录或真实 AI；原审计用例已恢复正常断言，发布验收执行完整 `--runxfail` 套件和 `-m audit_regression` 专项。

代码审阅和 UI 方案记录属于历史档案；当前教师操作以老师手册及[流程与前置条件](docs/teacher-workflows.md)为准。

## 角色与操作手册

各角色操作手册说明当前可用功能、操作步骤与前置条件；完整流程以对应角色手册及老师流程表为准。

快速走通建课、收作业、批阅、发布与学生复习，可从[新手上手指南](docs/quick-start.md)开始。

| 角色 | 手册 | 主要能力 |
|------|------|----------|
| 管理员 admin | [管理员手册](docs/admin.md) | 建号与重置密码、数据导出/恢复、一致性检查、日志排查 |
| 老师 teacher | [老师手册](docs/teacher.md) · [流程前置条件](docs/teacher-workflows.md) | 课程、名单、作业批阅与报告发布、知识图谱、考试 |
| 学生 student | [学生手册](docs/student.md) | 上传讲次作业、查看批改与考试成绩 |

角色手册用于查各自的操作流程、前置条件和异常场景。

## 功能概览

- **账号与权限**：admin / teacher / student 三角色；系统初始密码可继续使用（建议改成个人专用密码），一次性临时密码仍强制修改；管理员可启用 / 停用账号（停用后无法登录，课程内也不再显示）；支持按姓名 CSV 批量建号（用户名按拼音自动生成）；账号列表可按用户名 / 角色 / 状态 / 创建时间 / 末次登录排序与筛选
- **课程与名单**：按学科建课、批量选课；课程页只显示启用中的学生，移出学生需二次确认并清理核心教学记录；常规建号由管理员负责，小分表自动建号属于未完成验收的试验流程
- **课程结构**：一门课程下管理若干讲次与考试；讲次按判定统计正确率，考试独立保存分数与资料
- **讲次与讲义**：新建 / 编辑讲次（标题、说明、截止时间），每个讲次可上传「学生版讲义」与「教师版标准答案」两份 PDF；批阅时直接使用教师版，无需预处理
- **学生进度**：课程名单点进单个学生，查看其所有讲次的提交与正确率、所有考试的成绩与评语（学生主数据与密码由管理员维护）
- **考试与成绩**：分开 PDF、一体 PDF 或单试卷 AI 生成答案；支持识别、配图、教学分析和动态截图。小分表统一校验/匹配/事务写入，答卷 AI 评分修复分栏与队列状态；成绩保存即本人可见，不复用讲次发布流程，真实模型质量仍需评估
- **AI 批阅**：学生作业与标准答案两份文件整页渲染后一起送入多模态模型，逐题输出 OCR、判定（对 / 半对 / 错 / 无法判定）与评语，并按判定统计正确率
- **知识点标签与薄弱点分析**：保存作业范围不会调用 AI 或自动生成标签；教师可单独生成/编辑标签。完成批阅后可按标签做横向分析（同一讲全班共性问题）与纵向分析（同一学生跨讲次反复出错的知识点）。两类分析均有系统默认提示词，可复制 / 编辑，并在课程页按课程选择
- **学科知识图谱**：上传教材、考纲或讲义，由 AI 增量抽取概念和关系；支持分层可视化、出处追踪、防环、体检、分类及协作权限。回滚须通过状态校验，避免覆盖后续成果。详见 [知识图谱模块说明](docs/knowledge_graph.md)。
- **Digital Assistant 数字助手**：管理员、教师、学生登录后都有角色对应的助手，可用自然语言查询各自可见的数据并检索本角色正式手册；历史维护记录、设计草案和其他角色手册不参与操作步骤检索。数据查询按角色和归属过滤，只读；学生学习助手可汇总已发布作业、已录入成绩的考试和自己勾选的错题本三类错题，按知识点标签聚类并给出可点击的题目定位链接，不判断主动收录题的对错。支持叙述定位库内题、讨论具体解法、检索带出处的相似练习，显示配置模型和每条解答的模型标识；不接受贴图或粘贴试题直接解题。见[学生复习图文指南](docs/student-review-quick-start.html)。
- **MCP 服务目录**：内置 `mcp_server.py`（stdio）与 Flask 上的 HTTP `/mcp`（JSON-RPC over POST，默认不校验 Bearer，设置 `MCP_BEARER_TOKEN` 后强制），可向 Trae、Claude Desktop、Cursor 等 MCP 客户端开放工具。教师工具含 `ask_help`、`list_courses`、`list_lectures`、`lecture_status`、`find_student`、`student_report`、`list_exams`、`exam_scores`、`course_overview`、`pending_work`、`grading_queue`、`search_reports`、`ai_usage`、`list_prompts`、`get_prompt`、`lesson_plan`、`lecture_scope`；系统题库工具含 `bank_overview`、`list_bank_papers`、`get_bank_paper`、`get_bank_question`、`search_bank_questions`，以及写/审阅工具 `review_bank_answer`（记录 correct/wrong/missing/uncertain 并可写回答案）和 `list_bank_answer_reviews`，便于外部 AI 核对、补齐答案并留痕。仅允许教师或管理员账号；stdio 用 `GRADELOGY_USER` 固定身份（兼容旧的 `GRADELOGY_TEACHER`），HTTP 端点用 `MCP_USER`，未配置时回退到首个启用的管理员；`TEMPORARY_GLOBAL_TEACHER_ACCESS` 默认为开启，设为 `0` 后教师按课程成员关系过滤。接入前请评估学生成绩等数据是否可提供给该 MCP 客户端
- **人工复核与报告发布**：复核页逐题自动保存，也可按题批量复核；完成后生成报告。报告页单份发布或讲次页批量发布统一公开报告、逐题结果和错题/薄弱点；复核本身不公开，重新批阅先隐藏旧结果
- **学习可视化与复习**：课程雷达/趋势、讲次迷你图谱、图谱热力图、最多 5 项前置复习建议、私人文字/图片订正与错题打印；图表统计口径和权限限制见手册及审计
- **试卷与图谱迁移**：考试资料 ZIP 1.1 默认保留请求次数、模型与 Token 履历，可选原始 AI 请求/响应；导入履历单独展示、不重复计入本地消费，兼容旧包。另有试卷 Markdown/HTML/PNG 与发布快照；图谱迁移支持资料、治理历史和用量。均不能替代整站备份，见[考试包格式](docs/exam-package.md)
- **系统题库与自主复习**：ZIP 离线导入，或单试卷 PDF 解构后停留供教师核对，再手动生成母题资料。学生可浏览 / 搜索题库考题，以及本人课程已发布的校内考试真题；在行首勾选母题 / 小问加入错题本，母子题可分别折叠。支持待复习 / 已复习、带试卷出处的规则相似题，以及管理员 / 教师可核实的问题留言。见[模块说明](docs/system-question-bank.md)、[题库规划](planning/student-bank-notebook-plan-2026-12-06.md)与[校内真题规划](planning/student-school-exams-plan-2026-12-06.md)
- **错题复盘与建卡**：错题详情支持补录当时答案（记得程度 / 我的答案 / 错因 / 拍照）、生成 3 道变式题，以及把复盘转成复习卡片。建卡建议先在可见系统卡中按标签和题干匹配，再由 AI 生成「错因提醒 / 知识点」候选（带置信度，可编辑），采用后写入个人卡组并按内容指纹去重；单题 3 次/小时、全局 10 次/天限流，复杂几何题跳过。个人卡组仅本人可见，可在列表底部删除。见[卡片文档](docs/flashcards.md)
- **工程能力**：配置环境变量化、Docker 部署、日志轮转、每日自动备份、数据整体导出与恢复、一致性检查、访问与审计日志

## 架构

### 整份原卷批阅（不切题）

不再切题、不再裁剪图片，也不依赖 PDF 文字层。批阅时把两份文件的每一页渲染成图片，按顺序放进同一条消息交给模型：

```mermaid
flowchart LR
    A[学生扫描件 PDF / 图片] --> C[支持图片输入的模型<br/>逐题对照批阅]
    B[教师版标准答案 PDF] --> C
    C --> D[(SQLite questions 表)]
    D --> E[两栏复核页<br/>老师核对更正]
    E --> F[生成报告并显式发布]
    F --> G[学生查看批改与复习]
```

- `utilities/pdfgrade.py`：用 pypdfium2 把页面渲染成 JPEG，按 OpenAI 兼容的 `image_url` content part 发送；token 折算取决于模型和图片尺寸，历史估算不是固定费用
- 模型一次输出逐题 JSON：题号、OCR、标准答案要点、判定、建议分数、评语，以及总评与薄弱点
- 输出被截断时自动抢救已完整的题目；模型没返回的题不会凭空补
- 单次批阅超时 300 秒且不重试，失败由老师手动重试，避免卡死请求占住线程
- 批阅结果写入 `questions` 表；复核页可查看原页和题目定位框，对照文字更正结果，无需提前裁剪图片

### 技术栈

| 层 | 选型 |
|----|------|
| 后端 | Python 3.12 + Flask 3，Jinja2 模板，原生 CSS |
| 数据 | SQLite（WAL 模式），werkzeug 密码哈希 + Flask session |
| 文件读取 | pypdfium2 整页渲染为图片后发送，约 144dpi |
| 模型调用 | OpenAI 兼容 `/chat/completions`，urllib 直连，内置 429 退避与截断救援 |
| 部署 | gunicorn 单进程 8 线程，Docker / docker compose |

讲次批阅、通用 AI 与图谱建图共享一个顶层后台执行锁，线程池大小不等于实际并行任务数；考试分析等任务内部仍可并行。考试答卷的定位/裁图是独立试验管线，不属于上面的讲次“不切题”架构。

### 目录结构

```
GradeLogy/
├── app.py               # 应用工厂、路由与业务入口；导入不迁移或启动后台任务
├── wsgi.py              # 生产入口：显式迁移数据库并启动后台服务
├── db.py                # 数据库连接、Schema 与兼容迁移
├── config.py            # 配置中心：路径、端口、密钥、AI 全部走环境变量
├── ai_routes.py         # AI 设置、用量和调试载荷入口
├── grading_service.py   # 讲次批阅调度与自动扫描
├── utilities/           # PDF/考试/图谱/标签/会话/附件/删除/助手工具
├── templates/           # 登录、三端页面、批阅复核页、系统维护
├── static/              # style.css 与页面交互脚本（ui.js、teacher_ui.js、assistant.js 等）
├── docs/                # 角色手册、架构、配置、部署和测试指南
├── tests/               # unittest + pytest + Node 脚本回归
├── scripts/run_tests.py # 临时数据/空 AI 配置的完整测试入口
├── requirements-dev.txt # 运行依赖 + pytest
├── third_party/         # 内置知识图谱快照与独立授权
├── Dockerfile           # 单进程 gunicorn 多线程镜像，数据卷 /data
├── docker-compose.yml   # 一条命令起服务，数据落 ./data
├── data.sqlite          # 首次启动自动创建（已 gitignore）
├── logs/                # app.log，5MB 轮转（已 gitignore）
└── uploads/             # 学生提交与教师版 PDF（已 gitignore）
```

## 部署指南

- [单机简易部署（Windows / macOS）](docs/deploy-standalone.md)：无需技术背景，使用 Docker Desktop 在自己的电脑上运行。
- [腾讯云部署与自动发布](docs/deploy-tencent.md)：面向 Fork 用户，包含服务器初始化、GitHub Actions 自动部署、数据持久化与常见报错处理。
- 当前 `main` 和 `feat/multi-subject-phase1` 各有自动部署 workflow，分别使用 5000 / 7000 端口与独立数据目录；**workflow 尚无测试门禁**，不要随意推送触发部署。

## 文件存储

讲次批阅不提前生成切题文件；`uploads/` 还存考试附图、答卷和订正图片。主要布局如下（部分试验/导入文件仍平铺）：

```
uploads/
├── course_<课程 id>/
│   ├── lecture_<讲次 id>/
│   │   ├── <教师版答案与学生版讲义 PDF>
│   │   └── student_<学生 id>/<提交的 PDF / 图片>
│   └── exams/exam_<考试 id>/<试卷、答案与自动附图>
├── kg/<图谱 id>/<未归档源资料>
├── corrections/student_<学生 id>/<订正图片>
├── system_bank/paper_<随机标识>/<题库 PDF、附图与原始 source.zip>
├── answer_<考试 id>_<学生 id>_*.pdf  # 也可能是图片
└── scorecard_* / import_*           # 小分表与考试包导入文件
```

旧版平铺的**讲次附件**会在启动或恢复时迁入课程/讲次/学生结构并更新引用；迁移幂等。不能据此假定所有考试试验/导入文件也会自动重排目录。

讲次 OCR、判定与评语保存在 `questions` 表；当前讲次整页批阅的 `image_path` 留空。考试题目/附图存 `exams.scope_candidates`，逐题分数/答卷报告存 `exam_scores`，试卷发布快照存 `exam_publications`。

## 数据备份与迁移

管理员「系统维护」提供数据库在线快照 + `uploads/` 的 ZIP。它不包含日志、`ai_debug/` 目录、已归档图谱源文件或密钥文件；这些需单独保管。系统题库的原始 ZIP 随附件备份，可能自带 AI 记录，应按敏感资料保管。恢复前自动备份当前数据并撤销旧登录，旧备份会迁移。恢复尚未提供完整的运行中任务排空/原子切换，应先停止教学写入。独立图谱完整包可携带可读取的归档源资料，与整站备份范围不同。

全新安装（没有任何账号与课程数据）时，管理员首页会出现「系统初始化」卡片，可通过三步向导（`/setup`）直接导入备份 zip：先校验并预览包内账号 / 课程 / 附件数量，确认后才覆盖系统。已有数据时该向导自动关闭，改用「系统维护 → 从备份恢复」。

系统还会每天自动生成一份同样的完整备份到 `$DATA_DIR/backups`，保留最近 `BACKUP_KEEP` 份；管理员也可在「系统维护」页随时「立即备份」并下载历史备份。

同版本换目录也可直接停机拷贝整个数据目录（数据库与附件必须同源）。详细步骤、手动兜底与注意事项见 [管理员手册 · 备份与迁移](docs/admin.md#数据备份与迁移)。

## 路线图 / 已知限制

- [ ] 完善根因联动：已有标签与前置关系辅助分析，后续增加教师确认和复习路径闭环
- [x] 教师端任务布局：课程/讲次优先，宽屏批阅工作区、手机单题复核和图谱浏览分区
- [x] 基础学习可视化：雷达、趋势、迷你图谱、热力图与前置复习排序（权限待修项见审计）
- [ ] 复测反馈、教师确认和复习效果闭环；现有排序建议不等于完整自适应学习路径
- [ ] 图谱质量治理自动化：高置信同名合并、孤立节点下线一键应用，体检定时执行
- [ ] 图谱 GraphML 导入导出与版本差异对比（JSON 迁移包已支持）
- [ ] 整份原卷一次请求，页数过多时受模型上下文与输出上限限制 → 计划支持分批批阅（按页分组，仍不做切题）
- [ ] 各模型对整页图片的 token 折算差异较大（实测 1k~2k/页），成本需按模型实测
- [ ] 批改结果导出 Excel
- [x] 知识图谱增量建图、防环、成环报告、关系反向 / 删除、AI 体检与快照回滚
- [x] 知识图谱三级协作权限与空间 / 耗时 / Token 运营指标
- [x] 管理员 CSV 批量建号与教师课程名单维护
- [x] 每日自动备份与一键下载
- [x] 局域网访问、Docker 部署与配置解耦
- [x] 系统数据整体导出、恢复、一致性检查与修复
- [x] 全新系统初始化导入向导（备份 zip 三步导入）
- [x] 访问日志、登录与账号审计、AI 调用日志

## 安全提示

- `.env`、`data.sqlite`（含 API Key 与密码哈希）、`uploads/`、`.secret_key`、`logs/`、`backups/` 均在 `.gitignore` 中
- 默认 admin 密码可继续使用；正式部署建议首次登录后改成个人专用密码
- 备份包含敏感信息，请按机密文件保管
- `ai_debug/` 虽会脱敏 Key，但请求/响应可能包含学生作答与成绩；不属于公开日志或整站附件备份
- 当前教师全局策略使用 `TEMPORARY_GLOBAL_TEACHER_ACCESS=1`（默认）；学生本人/选课范围隔离始终有效。只有未来决定按课程隔离教师时才设 `0`；MCP 客户端也将获得所绑定教师的全局教学数据范围

## 第三方知识图谱集成

GradeLogy 内置了从 [cn-math-taxonomy](https://github.com/xiaoyang111222/cn-math-taxonomy)
集成的 K12 知识图谱——该项目由 xiaoyang111222 维护，按国家课程标准逐条核对，覆盖
11 个学科、4,234 个知识点、6,671 条先修关系。

**首次启动**：`initialize_app()` 自动从仓库快照尝试导入 11 张图谱，不调用 AI。只要存在任意一张名称以 `-CN-Math-Taxonomy` 结尾的图谱，就跳过全部种子；不自动补齐、不随数据版本升级。失败不阻塞启动，须检查图谱数量和日志。

**手工接入方式**：GradeLogy 提供转换工具 `utilities/cn_taxonomy_import.py`，读取
cn-math-taxonomy 的 `topics.json`（知识点）和 `dependencies.json`（先修关系），
按学科拆分后为每个学科生成独立的 GradeLogy 迁移包，通过 `import_graph` 一键导入
为 11 张独立图谱（数学、语文、英语、物理、化学、生物、历史、地理、道德与法治、
科学、思想政治）。

**原始数据快照**：`third_party/cn-math-taxonomy/` 下保存了 cn-math-taxonomy
v2026.11.27 的 topics.json 和 dependencies.json 供离线使用；完整授权条款见
该目录下的 LICENSE.txt。

**使用方法**：

```bash
# 使用仓库离线快照转换（通常不需要再次导入已经灌入的种子）
.venv/bin/python utilities/cn_taxonomy_import.py \
  --topics third_party/cn-math-taxonomy/topics.json \
  --deps third_party/cn-math-taxonomy/dependencies.json \
  --output ./kg-import-zips --source-version "v2026.11.27"

# 按需在知识图谱页上传包并指定名称；不会覆盖同名图谱
```

原始 6,671 条依赖过滤跨学科边后生成 6,661 条图内关系。学科筛选使用重复的 `--prefix cnm --prefix cne`；名称覆盖使用 `--prefix-override cnm=数学`。更多细节见[外部图谱接入](docs/knowledge_graph.md#10-外部知识图谱接入cn-math-taxonomy)。

**授权**：cn-math-taxonomy 数据遵循 CC BY-NC 4.0（非商业免费、需署名），
商业使用需单独授权。转换脚本本身是 GradeLogy 自主代码，遵循 MIT。
详见 [LICENSE 附录](#许可证)。

## 许可证

本项目以 [MIT License](LICENSE) 发布，可自由使用、修改与再分发，保留版权声明即可。

### 第三方知识图谱数据（CC BY-NC 4.0）

GradeLogy 内置/导入的 cn-math-taxonomy 知识图谱数据及从其派生的数据库记录
**不适用 MIT**，而是遵循 [Creative Commons Attribution-NonCommercial 4.0
International](https://creativecommons.org/licenses/by-nc/4.0/)。

署名示例：

> 知识图谱数据来源：[cn-math-taxonomy](https://github.com/xiaoyang111222/cn-math-taxonomy)
> by xiaoyang111222, licensed under CC BY-NC 4.0

完整许可证文本见 [third_party/cn-math-taxonomy/LICENSE.txt](third_party/cn-math-taxonomy/LICENSE.txt)。
GradeLogy 代码和 cn-math-taxonomy 数据的授权边界说明见根目录 [LICENSE](LICENSE)。

### 数据合规

系统会保存学生学籍号、手写作答扫描件，并把这些材料通过图片形式发送给你配置的 AI 服务商。**部署者自行负责学生个人信息的安全与合规**，包括但不限于：

- 访问控制（一次性临时密码强制改密、按班级授权、离职教师账号回收）
- 数据留存期限（毕业或课程结束后清理 `uploads/` 与数据库）
- 所用 AI 服务商的数据处理与留存条款，以及是否可用于训练
- 向学生及其监护人告知数据用途，遵守当地教育数据相关规定
