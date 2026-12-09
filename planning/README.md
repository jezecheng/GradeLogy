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
| [统一学生卡片中心](unified-card-library-plan-2026-12-09.md) | planning / Stage A–C synthetic pass | replica/自动同步语义已确认；迁移适配器与 Anki→我的卡片桥接通过 80 项合成回归；生产数据对账/切换仍待隔离副本。 |
