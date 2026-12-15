# Planning documents

This folder contains implementation plans and their completion records.

## Status convention

- `analysis`: current code and behavior are being verified.
- `planned`: scope, dependencies, and acceptance checks are ready for implementation.
- `in progress`: implementation or validation is underway.
- `completed`: all accepted items have implementation evidence, tests, documentation updates, and any required migration checks.
- `deferred` / `out of scope`: record the reason and any follow-up decision.

Do not mark a plan completed merely because code changes are present. Update the plan with per-item status and evidence when work is finished.

## Plans

| Document | Status | Source / notes |
| --- | --- | --- |
| [课程试卷关联与管理员统一 AI 配置](course-exam-materials-and-central-ai-2026-12-10.md) | completed (offline validation) | 课程成绩/批改/报告退役，工作台传输与学生勾选保留；1476 项与 162 子测试通过，未提交或部署。 |
| [考试工作台人工确认、标签语义归一与 Prompt 文件化](exam-workbench-tag-library-prompt-registry-2026-12-10.md) | completed (offline validation) | 1496 passed、172 subtests passed；八阶段本地提交完成，尚未推送。 |
| [项目模块化重构计划](project-refactor-plan-2026-12-11.md) | completed through stage 7 (offline validation; stages 0–6 pushed) | 阶段 6 migration registry v1–v18 收纳旧 Schema/data migration；阶段 7 CLI/legacy inventory 已验收但未推送。 |
| [Legacy exam grading inventory](legacy-exam-grading-inventory-2026-12-11.md) | completed (reference audit) | 停用危险旧 VLM 探针入口；保留有提示词/历史数据引用的评分模块与字段，等待负责人决定进一步清理。 |
| [UX improvement plan](ux-improvement-plan.md) | analysis | Uploaded source copied verbatim; validate every claim against the current checkout before implementation. |
| [Code and UX assessment](ux-improvement-assessment.md) | completed | Current-code audit, local/preproduction reproduction notes, sub-agent review, and implementation status. |
| [Implementation plan](implementation-plan-2026-11-22.md) | completed | Workstreams, parallel sub-agent integration, test results, and delivery record. |
| [Test failure repair plan](test-failures-fix-plan-2026-12-05.md) | historical baseline | Earlier `0756c33` failures; not the current suite result. See the [2026-12-05 documentation and test audit](../docs/documentation-audit-2026-12-05.md). |
| [学生题库错题本与反馈](student-bank-notebook-plan-2026-12-06.md) | completed (MVP) | 学生主动选小问、母题上下文复习、相似规则 placeholder 与管理质量留言；后续规则配置 / 通知另列规划。 |
| [学生行首选题与校内考试真题](student-school-exams-plan-2026-12-06.md) | completed | 行首 checkbox、母子题独立折叠、本人课程学生发布快照与校内考试错题收录；1085 项完整测试通过。 |
| [统一学生卡片中心](unified-card-library-plan-2026-12-09.md) | Stages A–E completed in synthetic/code validation; F1–F2 synthetic-only; F3 blocked | 卡片中心、丰富导入、跨库查重及迁移前只读报告已实现；实际数据对账与切换仍等经批准的脱敏副本和审批。 |
| [公共 Anki 切换/回滚手册](public-anki-cutover-runbook-2026-12-09.md) | blocked pending sanitized copy and approvals | 执行前清单、隔离副本演练和回滚限制；不授权访问生产数据。 |
| [UX × 教研统一审阅意见](ux-education-unified-review-2026-12-10.md) | completed (review only) | 独立 UX/教研模型审阅、当前代码核对及学习辅助建议；未实施代码改动。 |
| [UX 与教研分阶段实施计划](ux-education-implementation-plan-2026-12-10.md) | completed (Stage 8 deferred) | 阶段 0–7 完成；1470 项与 162 子测试通过；移动/缩放/键盘/读屏终验由用户确认通过，具体设备与逐项证据未提供。 |
| [学生图片题目分析 UX 需求重整](student-image-question-ux-reframe-plan-2026-12-15.md) | in progress | Gemini 3.8 Flash UX 审查已纳入；B 方案预览确认与 SSE 流式输出已实现；待浏览器/真实网关验收并继续诊断时延。 |
