"""Forward-only additive columns from the original application initializer."""


def _columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _add_columns(db, table, additions):
    columns = _columns(db, table)
    if not columns:
        return set()
    added = set()
    for name, ddl in additions:
        if name not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
            columns.add(name)
            added.add(name)
    return added


def add_core_application_columns(db):
    """Version legacy app-owned columns and their data-preserving backfill."""
    _add_columns(db, "submissions", (
        ("report_md", "TEXT DEFAULT ''"),
        ("report_detail", "TEXT DEFAULT ''"),
        ("report_published", "INTEGER DEFAULT 0"),
        ("review_skipped", "INTEGER DEFAULT 0"),
        ("prior_attempts", "INTEGER NOT NULL DEFAULT 0"),
    ))
    _add_columns(db, "lectures", (
        ("student_pdf", "TEXT DEFAULT ''"),
        ("scope_candidates", "TEXT DEFAULT ''"),
        ("scope_selected", "TEXT DEFAULT ''"),
        ("tags_generated_scope", "TEXT DEFAULT ''"),
        ("answer_pages", "TEXT DEFAULT ''"),
        ("calc_tolerance", "REAL DEFAULT 0"),
        ("summary_md", "TEXT DEFAULT ''"),
        ("summary_at", "TEXT DEFAULT ''"),
    ))
    _add_columns(db, "courses", (
        ("grade_prompt_id", "INTEGER DEFAULT 0"),
        ("report_prompt_id", "INTEGER DEFAULT 0"),
        ("tag_horizontal_prompt_id", "INTEGER DEFAULT 0"),
        ("tag_vertical_prompt_id", "INTEGER DEFAULT 0"),
        ("calc_tolerance", "REAL DEFAULT 0"),
        ("subject", "TEXT NOT NULL DEFAULT '物理'"),
        ("workspace_owner_id", "INTEGER NOT NULL DEFAULT 0"),
    ))

    weak_point_columns = _add_columns(db, "student_weak_points", (
        ("status_lecture_id", "INTEGER DEFAULT 0"),
        ("right_streak", "INTEGER DEFAULT 0"),
    ))
    if "status_lecture_id" in weak_point_columns:
        db.execute(
            "UPDATE student_weak_points SET status_lecture_id=COALESCE("
            "(SELECT lecture_id FROM submissions "
            "WHERE submissions.id=student_weak_points.source_submission_id),0)")

    _add_columns(db, "users", (
        ("must_change_password", "INTEGER DEFAULT 0"),
        ("student_no", "TEXT DEFAULT ''"),
        ("last_login_at", "TEXT DEFAULT ''"),
        ("active", "INTEGER NOT NULL DEFAULT 1"),
    ))
    _add_columns(db, "ai_api_keys", (("model", "TEXT DEFAULT ''"),))


def add_student_variant_metadata(db):
    """Add explicit exercise type and selected-concept provenance to AI variants."""
    _add_columns(db, "student_variant_questions", (
        ("question_type", "TEXT NOT NULL DEFAULT ''"),
        ("tested_concepts_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("source_parts_json", "TEXT NOT NULL DEFAULT '[]'"),
    ))


def add_student_assistant_conversation_version(db):
    """Add optimistic-lock revisions to existing student assistant conversations."""
    return _add_columns(db, "student_assistant_conversations", (
        ("version", "INTEGER NOT NULL DEFAULT 1"),
    ))
