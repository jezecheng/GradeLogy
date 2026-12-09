# 文档索引与维护规则

核对日期：**2026-12-05**，代码起点 `d270173`。第二轮已修复原审计用例并按用户要求采用教师全局/学生本人数据权限，详见[审计与修复记录](documentation-audit-2026-12-05.md)。有 UI 入口或离线测试通过仍不等于真实模型质量已验收。

> 2026-12-09 增补：学生错题答案补录、AI 变式题、错题 → 建卡建议（系统卡匹配 + AI 候选 + 限流与去重）、个人卡组删除、卡片列表 LaTeX 渲染已同步到[学生手册](student.md)与[卡片文档](flashcards.md)。

## 当前操作说明（面向使用者）

| 文档 | 用途 | 数字助手 |
|---|---|---|
| [教师流程与前置条件](teacher-workflows.md) | 教师各流程的准入条件、主路径、分支和代码实现索引 | 教师助手优先检索 |
| [老师手册](teacher.md) | 教师功能细节、页面使用、异常处理 | 教师助手检索 |
| [学生手册](student.md) | 学生提交、公开结果、考试、薄弱点、错题本（答案补录 / 变式题 / 建卡建议）和学习助手错题分析 | 学习助手检索 |
| [学生错题复习上手指南](student-review-quick-start.html) · [LaTeX](student-review-quick-start.tex) | 学生视角红框截图：选题、收录、相似题、复习勾选、叙述定位与助手讨论；LaTeX 可用 TeXPage 的 XeLaTeX 编译 | 图文实测指南；正式流程同步在学生手册 |
| [管理员手册](admin.md) | 账号、系统维护、备份恢复和日志 | 系统助手检索 |
| [知识图谱模块说明](knowledge_graph.md) | 图谱形成、组织、治理接口，以及标签匹配在报告/横向/纵向/薄弱点中的消费链路 | 教师助手检索 |
| [卡片学习设计与使用](flashcards.md) | 系统卡组/自导入卡组、Note/Card 模型、发布订阅、错题建卡建议、个人卡组删除、旧数据迁移、质量门禁与设计参考 | 学生/管理员按需查阅；设计说明 |
| [系统题库](system-question-bank.md) | ZIP 格式、科目/年份/考试性质目录、母题索引及后续学生能力边界 | 操作步骤分别同步在管理员/教师/学生手册 |
| [新手上手指南](quick-start.md) | 文字流程与经筛选、不含学生身份/作答/成绩的界面示例 | 不作为助手检索源；Markdown 与教师流程表为可维护的当前说明 |

助手的角色文档清单在 `utilities/assistant.py:HELP_DOCS_BY_ROLE`。教师检索顺序是 `teacher-workflows.md`、`teacher.md`、`knowledge_graph.md`；学生和管理员分别只检索各自角色手册。`ask_help` 会附带回答约束及命中的当前手册章节。改动操作步骤时同步更新对应手册、助手检索和测试；不要让助手检索 README 摘要、历史维护记录或设计草案回答当前流程。

教师流程答案须明确区分「必须条件 / 可选或推荐 / 操作顺序 / 完成后的状态」，尤其不能混淆手动与自动批阅、生成报告与发布报告，以及讲次作业、考试成绩与试卷资料。当前权限开关 `TEMPORARY_GLOBAL_TEACHER_ACCESS` 默认为 `1`，课程/图谱范围见教师流程表与部署配置。

知识图谱不是判分依据：逐题判定由批阅模型给出，图谱只提供标签匹配、前置归因和学生薄弱点聚合。改动图谱消费逻辑时，同步更新 `knowledge_graph.md` 的下游消费章节与 `teacher.md` 的报告/分析说明。

## 部署和开发

- [单机 Docker 部署](deploy-standalone.md)
- [腾讯云部署与自动发布](deploy-tencent.md)
- [本地开发环境](local-development.md)
- [开发与维护指南](ai-development.md)
- [代码结构与数据流](architecture.md)
- [配置参考](configuration.md)：Python 环境变量与 Compose 传入范围
- [考试资料包格式](exam-package.md)：AI 来源履历、可选私有载荷、导入边界与体积估算
- [Trae 试卷处理 Prompt](prompts/trae-deepseek41flash-exam-processing.md)：Trae + DeepSeek 4.1 Flash / 火山 Token 配置及共享工作区安全边界；须按当前模型能力和费率核实
- [测试流程与补测指南](testing.md)：pytest 全量入口、数据/网络隔离、正常审计回归与发布验收

开发/测试/配置文档不进入角色操作助手检索；用户功能与已知限制应同步写进正式角色手册，而不是只放在审计报告里。

部署说明必须与 Docker Compose、`wsgi:app`、数据目录、权限环境变量和实际 Actions workflow 保持一致。外部接口分两类：

- **MCP stdio**：`mcp_server.py`，固定 `GRADELOGY_USER`（兼容旧名 `GRADELOGY_TEACHER`），教师/管理员身份，题库含答案核对写工具（`review_bank_answer` 可改写题库答案）。
- **MCP HTTP `/mcp`**：默认关闭（返回 404），需显式 `MCP_HTTP_ENABLED=1` 才启用；启用后默认无鉴权，可设 `MCP_BEARER_TOKEN` 强制 Bearer。身份取 `MCP_USER`/`GRADELOGY_USER`，未配置回退首个启用管理员。
- **普通 HTTP 接口**：`/api/exam-drafts`、`/api/exam-drafts/<id>`、`/api/exam-drafts/<id>/updates`、`/api/exam-drafts/<id>/enrich`、`/api/ai-operations/<id>`，供外部系统读写考试包草稿和触发异步补全；支持 base64 图片出入；`GRADELOGY_API_TOKEN` 鉴权，未设置时无鉴权。

草稿读写工具（`list_exam_drafts`、`get_exam_draft`、`update_exam_draft`）通过 `surface=chat` 默认过滤对网页数字助手不可见、不可调用，仅 MCP/HTTP 外部客户端可用。部署前须明确这些接口的暴露边界和鉴权配置。

## 历史记录和方案

- `maintenance-progress.md`：截至 2026-11-18 的审计/维护快照，不代表当前行为。
- `ui-design.md`：2026-11-18 的教师界面方案，不是当前页面行为规范。
- `planning/` 与 `outputs/`：按各自日期保留的计划、评估和实施证据；状态应以记录日期和代码基线理解。
- `../deploy/README.md`：旧部署指南入口，仅用于提示迁移到当前部署文档。
- [文档与测试审计（2026-12-05）](documentation-audit-2026-12-05.md)：本轮基线、缺陷复现、补测优先级和实际验证结果。
- `../planning/test-failures-fix-plan-2026-12-05.md`、`../test-failures-fix-report/`：较早代码基线的失败修复证据，不表示当前仍有 141 个失败。

## 冲突处理

1. 运行代码、权限校验和回归测试是实际行为依据；
2. `teacher-workflows.md` 是教师主流程、依赖关系和 prerequisites 的规范事实表，也是教师助手首选来源；
3. 角色手册解释页面操作与异常；
4. 有日期/代码基线的评估和规划材料仅作为历史证据，不覆盖当前实现。

每次影响业务流程的提交，应同步相关流程手册、角色手册、数字助手角色检索范围和检索回归测试。发布前至少验证教师常问的「手动批阅前置条件」「自动批阅未触发原因」「报告生成/发布条件」及学生端「待公布」含义。

文档链接/锚点与当前功能问答由 `tests/test_documentation.py` 验证。发布同时执行[测试指南](testing.md)的完整套件和已知缺陷阻断检查；当前部署 workflow 尚未自动执行这些检查。
