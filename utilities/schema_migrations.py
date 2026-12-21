"""Ordered, forward-only and transactional SQLite schema migrations."""

from dataclasses import dataclass

from utilities.system_bank_migrations import (
    add_import_workflow_columns, rebuild_bank_pdf_check)
from utilities.student_exam_review_migrations import migrate_review_mastered_status
from utilities.anki_migrations import migrate_card_type_check
from utilities.ai_schema_migrations import (
    add_operation_usage_columns, create_ai_keys_and_import_legacy)
from utilities.assessment_schema_migrations import (
    add_exam_scoring_columns, add_question_scoring_columns,
    add_exam_workspace_columns)
from utilities.flashcard_migrations import (
    add_card_library_columns, add_legacy_scheduling_columns,
    migrate_legacy_flashcards_to_decks)
from utilities.legacy_schema_migrations import rename_homeworks_to_lectures
from utilities.legacy_additive_migrations import (
    add_core_application_columns, add_student_variant_metadata,
    add_student_assistant_conversation_version)
from utilities.knowledge_graph_schema_migrations import add_build_recovery_state
from utilities.prompt_schema_migrations import remove_prompt_kind_check
from utilities.tag_schema_migrations import ensure_tag_sync_schema
from utilities.legacy_data_migrations import import_legacy_teacher_memberships_and_ai_keys
from utilities.canonical_tag_migrations import (
    ensure_canonical_tag_schema, ensure_canonical_tag_suggestion_schema,
    ensure_english_bulk_tag_schema, ensure_english_tag_batch_paper_scope)
from utilities.student_practice_migrations import (
    add_student_practice_error_card_lineage, create_student_practice_attempts,
    create_student_practice_error_events, create_student_practice_variant_scheduler)
from utilities.student_tex_workbench_migrations import create_student_tex_workbench_v28
from utilities.student_latex_migrations import create_student_latex_v29
from utilities.student_manual_question_migrations import make_manual_questions_standalone


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    apply: object
    repair: bool = False
    requires_schema: bool = False
    before_schema: bool = False


def _add_student_review_state(db):
    """Add reversible-dismiss/mastered fields without rewriting existing rows."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(student_question_reviews)")}
    if "status" not in columns:
        db.execute("ALTER TABLE student_question_reviews ADD COLUMN status TEXT NOT NULL DEFAULT 'open'")
        columns.add("status")
    if "dismissed" not in columns:
        db.execute("ALTER TABLE student_question_reviews ADD COLUMN dismissed INTEGER NOT NULL DEFAULT 0")
        columns.add("dismissed")
    if "mastered_at" not in columns:
        db.execute("ALTER TABLE student_question_reviews ADD COLUMN mastered_at TEXT DEFAULT NULL")


MIGRATIONS = (
    Migration(1, "student-question-review-state", _add_student_review_state, repair=True),
    Migration(2, "system-bank-pdf-check-rebuild", rebuild_bank_pdf_check,
              repair=True, requires_schema=True),
    Migration(3, "system-bank-import-workflow-columns", add_import_workflow_columns,
              repair=True),
    Migration(4, "student-exam-review-mastered-status", migrate_review_mastered_status,
              repair=True),
    Migration(5, "anki-card-type-check", migrate_card_type_check,
              repair=True, requires_schema=True),
    Migration(6, "ai-operation-usage-columns", add_operation_usage_columns,
              repair=True),
    Migration(7, "assessment-scoring-columns", add_exam_scoring_columns,
              repair=True),
    Migration(8, "question-scoring-and-source-columns", add_question_scoring_columns,
              repair=True),
    Migration(9, "flashcard-library-additive-columns", add_card_library_columns,
              repair=True),
    Migration(10, "legacy-flashcard-scheduling-state", add_legacy_scheduling_columns,
              repair=True),
    Migration(11, "legacy-flashcards-to-shared-decks", migrate_legacy_flashcards_to_decks,
              repair=True),
    Migration(12, "knowledge-graph-build-recovery-state", add_build_recovery_state,
              repair=True),
    Migration(13, "rename-homework-schema-before-current-ddl",
              rename_homeworks_to_lectures, repair=True, before_schema=True),
    Migration(14, "core-application-additive-columns",
              add_core_application_columns, repair=True),
    Migration(15, "exam-workspace-additive-columns-and-marks-backfill",
              add_exam_workspace_columns, repair=True),
    Migration(16, "remove-legacy-prompt-kind-check", remove_prompt_kind_check,
              repair=True),
    Migration(17, "tag-catalog-and-source-link-schema", ensure_tag_sync_schema,
              repair=True),
    Migration(18, "legacy-teacher-membership-and-ai-key-import",
              import_legacy_teacher_memberships_and_ai_keys),
    Migration(19, "student-variant-exercise-metadata", add_student_variant_metadata,
              repair=True),
    Migration(20, "canonical-tag-review-storage-no-backfill",
              ensure_canonical_tag_schema, repair=True),
    Migration(21, "canonical-tag-ai-suggestions-and-review-events",
              ensure_canonical_tag_suggestion_schema, repair=True),
    Migration(22, "english-bulk-tag-generation-and-label-dedup",
              ensure_english_bulk_tag_schema, repair=True),
    Migration(23, "english-tag-generation-one-paper-per-batch",
              ensure_english_tag_batch_paper_scope, repair=True),
    Migration(24, "student-variant-practice-attempts",
              create_student_practice_attempts, repair=True),
    Migration(25, "student-practice-personal-error-events",
              create_student_practice_error_events, repair=True),
    Migration(26, "personal-error-card-lineage-and-staging",
              add_student_practice_error_card_lineage, repair=True),
    Migration(27, "student-practice-variant-spaced-scheduler",
              create_student_practice_variant_scheduler, repair=True),
    Migration(28, "student-private-tex-workbench-projects",
              create_student_tex_workbench_v28, repair=True),
    Migration(29, "student-latex-compile-jobs-and-local-packages",
              create_student_latex_v29, repair=True),
    Migration(30, "student-manual-questions-course-optional-and-image-analysis",
               make_manual_questions_standalone, repair=True),
    Migration(31, "student-assistant-conversation-optimistic-version",
              add_student_assistant_conversation_version, repair=True),
    Migration(32, "student-manual-question-subquestions",
              make_manual_questions_standalone, repair=True),
    Migration(33, "ai-key-library-and-scene-bindings",
              create_ai_keys_and_import_legacy, repair=True),
)


def apply_before_schema(db, migrations=MIGRATIONS):
    """Run idempotent legacy name normalizers before current CREATE TABLE DDL.

    These actions are repeated by the regular versioned runner after DDL, where
    their versions are recorded in order. Keeping the preflight unrecorded avoids
    marking a high migration version before lower schema-dependent versions.
    """
    for migration in sorted(migrations, key=lambda item: item.version):
        if not migration.before_schema:
            continue
        savepoint = f"schema_preflight_{migration.version}"
        db.execute(f"SAVEPOINT {savepoint}")
        try:
            migration.apply(db)
            db.execute(f"RELEASE {savepoint}")
        except BaseException:
            db.execute(f"ROLLBACK TO {savepoint}")
            db.execute(f"RELEASE {savepoint}")
            raise


def apply_pending(db, migrations=MIGRATIONS, *, schema=None):
    """Apply unapplied migrations in version order, recording each atomically.

    Existing databases without a history table are adopted in-place: every
    migration remains schema-aware and idempotent, so pre-existing columns and
    rows are preserved before the migration version is recorded.
    """
    db.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY,name TEXT NOT NULL,"
        "applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
    applied = {row[0]: row[1] for row in db.execute(
        "SELECT version,name FROM schema_migrations")}
    completed = []

    def apply_migration(migration):
        if migration.requires_schema:
            if schema is None:
                raise RuntimeError(
                    f"迁移 {migration.name} 需要显式传入目标 Schema")
            migration.apply(db, schema)
        else:
            migration.apply(db)

    for migration in sorted(migrations, key=lambda item: item.version):
        existing_name = applied.get(migration.version)
        if existing_name is not None:
            if existing_name != migration.name:
                raise RuntimeError(
                    f"数据库迁移版本 {migration.version} 名称不匹配："
                    f"{existing_name!r} != {migration.name!r}")
            if not migration.repair:
                continue
            savepoint = f"schema_repair_{migration.version}"
            db.execute(f"SAVEPOINT {savepoint}")
            try:
                apply_migration(migration)
                db.execute(f"RELEASE {savepoint}")
            except BaseException:
                db.execute(f"ROLLBACK TO {savepoint}")
                db.execute(f"RELEASE {savepoint}")
                raise
            continue
        savepoint = f"schema_migration_{migration.version}"
        db.execute(f"SAVEPOINT {savepoint}")
        try:
            apply_migration(migration)
            db.execute("INSERT INTO schema_migrations(version,name) VALUES(?,?)",
                       (migration.version, migration.name))
            db.execute(f"RELEASE {savepoint}")
        except BaseException:
            db.execute(f"ROLLBACK TO {savepoint}")
            db.execute(f"RELEASE {savepoint}")
            raise
        completed.append(migration.version)
    return completed


def migrate_student_reviews_schema(db):
    """Compatibility entry point for callers/tests predating the registry."""
    return _add_student_review_state(db)
