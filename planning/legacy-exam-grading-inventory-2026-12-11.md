# Legacy exam grading inventory (2026-12-11)

This is a reference inventory, not approval to delete historical code, columns,
prompt definitions, database files, or user data. Checks below are static/offline;
no application or production database was opened for this inventory.

## Historical VLM probe

| Item | Finding | Action |
| --- | --- | --- |
| `test_exam_grading_vlm.py` | Root-level manual probe reads the obsolete `ai_config` table, accepts an answer-sheet path and sends image payloads using `requests`. Its imports do not issue a request, but its previous `main()` could read local configuration and invoke a real provider. | CLI entrypoint now exits with a retired warning before any DB/image/network action. Kept in place pending owner confirmation before moving/deleting it. Do not import/call its legacy helper functions. |
| Default test discovery | The root file has no pytest tests; the supported offline runner is `scripts/run_tests.py`. | Regression test invokes only the guarded `main()` and verifies it exits as retired. |

## Retired grading pipeline and retained compatibility

| Item | Reference audit | Disposition |
| --- | --- | --- |
| `utilities/exam_grading.py` | No active grade/upload/report route imports its pipeline. `utilities/prompts_catalog.py` still lazily imports it to display historical exam-grading prompt text; the admin prompt catalog is an active UI. | Keep for now; removing it also requires an explicit prompt-catalog decision and tests. No pipeline invocation was found in Web/MCP/CLI call sites. |
| Retired endpoints / operations | `app.py` keeps endpoint names in `RETIRED_EXAM_ENDPOINTS`; tests assert grade/upload/report URLs are absent. AI debug/history paths filter `exam_grading`; exam deletion removes matching historical operations. | These are compatibility/privacy safeguards, not dead code. Preserve until a separate retention review authorizes cleanup. |
| `utilities/exam_import.py`, `exam_wrong.py`, `exam_report.py` | `exam_wrong.py` still imports score normalization/source-map helpers and is called by exam deletion cleanup; `exam_report.py` has direct regression tests but no active Web call was found. | These are not safe bulk-deletion candidates. Preserve cleanup/helper behavior pending a separate ownership and historical-data review. |
| Historical score fields | `exam_scores` legacy answer/report/scorecard fields are retained by assessment migrations; upload cleanup reads old `answer_sheet` attachments, and score-analysis helpers/tests still know `per_question_scores`. Regression tests ensure retired endpoints do not expose or rewrite historical values. | Do not drop columns, attachments, or utilities in this phase. |

Static searches covered Python Web/app/routes, tests, utility imports and prompt catalog. A lack of direct pipeline callers does not prove old database rows or files are disposable.

## Kept generic offline tools

- `tools/check_system_bank_coverage.py` remains a read-only SQLite audit CLI. It validates required tables/columns, reports malformed inputs, rejects an output path equal to the database, writes HTML atomically, and does not run AI.
- `scripts/build_exam_batch.py`, `scripts/measure_exam_package.py`, and `scripts/exam_toolkit/` remain supported offline utilities; their existing CLI contracts and source paths are unchanged.
- `Papers/`, `outputs/`, generated reports, and task-specific scripts are user inputs/artifacts. Nothing under those paths was moved, deleted, rewritten, or staged.

## Follow-up requiring owner decision

1. Decide whether the retired VLM probe should be removed or moved to an explicitly non-runnable manual archive.
2. Decide whether historical prompt catalog entries and `utilities/exam_grading.py` source should remain visible for auditing.
3. Set retention/backup policy before any historical grading columns or attachment-cleanup references are removed.
