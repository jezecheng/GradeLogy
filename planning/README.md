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
| [UX improvement plan](ux-improvement-plan.md) | analysis | Uploaded source copied verbatim; validate every claim against the current checkout before implementation. |
| [Code and UX assessment](ux-improvement-assessment.md) | completed | Current-code audit, local/preproduction reproduction notes, sub-agent review, and implementation status. |
| [Implementation plan](implementation-plan-2026-11-22.md) | completed | Workstreams, parallel sub-agent integration, test results, and delivery record. |
| [Test failure repair plan](test-failures-fix-plan-2026-12-05.md) | historical baseline | Earlier `0756c33` failures; not the current suite result. See the [2026-12-05 documentation and test audit](../docs/documentation-audit-2026-12-05.md). |
| [学生题库错题本与反馈](student-bank-notebook-plan-2026-12-06.md) | completed (MVP) | 学生主动选小问、母题上下文复习、相似规则 placeholder 与管理质量留言；后续规则配置 / 通知另列规划。 |
| [学生行首选题与校内考试真题](student-school-exams-plan-2026-12-06.md) | completed | 行首 checkbox、母子题独立折叠、本人课程学生发布快照与校内考试错题收录；1085 项完整测试通过。 |
| [统一学生卡片中心](unified-card-library-plan-2026-12-09.md) | Stage A–E implementation; Stage F synthetic rehearsal | 卡片中心、丰富导入、跨库查重和迁移前只读报告已实现；实际数据对账与切换仍阻塞。 |
| [公共 Anki 切换/回滚手册](public-anki-cutover-runbook-2026-12-09.md) | blocked pending sanitized copy and approvals | 执行前清单、隔离副本演练和回滚限制；不授权访问生产数据。 |
| [UX × 教研统一审阅意见](ux-education-unified-review-2026-12-10.md) | completed (review only) | 独立 UX/教研模型审阅、当前代码核对及学习辅助建议；未实施代码改动。 |
| [UX 与教研分阶段实施计划](ux-education-implementation-plan-2026-12-10.md) | in progress (responsive validation partial) | 阶段 0–6 已实施；全量测试 1470 项与 162 子测试通过；390px 学生/教师页面、247px 窄屏代理均无页面级溢出；200% zoom、完整键盘和读屏验收待完成。 |
