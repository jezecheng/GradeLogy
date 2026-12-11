"""Forward-only additive system-bank schema migrations."""


def add_import_workflow_columns(db):
    publication_columns = {row[1] for row in db.execute(
        "PRAGMA table_info(exam_publications)")}
    if "questions_json" not in publication_columns:
        # Never construct historical student-visible snapshots from teacher drafts.
        db.execute(
            "ALTER TABLE exam_publications ADD COLUMN questions_json "
            "TEXT NOT NULL DEFAULT '[]'")

    review_columns = {row[1] for row in db.execute(
        "PRAGMA table_info(student_bank_question_reviews)")}
    if "selected_parts" not in review_columns:
        db.execute(
            "ALTER TABLE student_bank_question_reviews ADD COLUMN selected_parts "
            "TEXT NOT NULL DEFAULT '[]'")
    if "revision" not in review_columns:
        db.execute(
            "ALTER TABLE student_bank_question_reviews ADD COLUMN revision "
            "INTEGER NOT NULL DEFAULT 0")

    paper_columns = {row[1] for row in db.execute(
        "PRAGMA table_info(system_bank_papers)")}
    if "source_content_hash" not in paper_columns:
        db.execute(
            "ALTER TABLE system_bank_papers ADD COLUMN source_content_hash "
            "TEXT NOT NULL DEFAULT ''")
        paper_columns.add("source_content_hash")
    db.execute(
        "UPDATE system_bank_papers SET source_content_hash=content_hash "
        "WHERE source_content_hash='' AND source_type='zip'")
    for column, ddl in (
            ("workflow_status", "TEXT NOT NULL DEFAULT 'ready'"),
            ("workflow_token", "TEXT NOT NULL DEFAULT ''"),
            ("workflow_error", "TEXT NOT NULL DEFAULT ''"),
            ("workflow_operation_id", "INTEGER NOT NULL DEFAULT 0"),
            ("workflow_selected", "TEXT NOT NULL DEFAULT '[]'"),
            ("generation_started", "INTEGER NOT NULL DEFAULT 0"),
            ("pdf_pages", "INTEGER NOT NULL DEFAULT 0")):
        if column not in paper_columns:
            db.execute(f"ALTER TABLE system_bank_papers ADD COLUMN {column} {ddl}")
            paper_columns.add(column)
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_system_bank_source_hash "
        "ON system_bank_papers(source_content_hash) WHERE source_content_hash<>''")

    for table in ("system_bank_papers", "system_bank_questions"):
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if "updated_at" not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
            columns.add("updated_at")
        if "ai_marks" not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN ai_marks TEXT NOT NULL DEFAULT '[]'")
        db.execute(f"UPDATE {table} SET updated_at=created_at WHERE updated_at=''")
