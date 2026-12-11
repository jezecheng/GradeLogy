"""Forward-only additive system-bank schema migrations."""

import re


def rebuild_bank_pdf_check(db, schema):
    """Replace the legacy ZIP-only paper CHECK while preserving IDs/children."""
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE name='system_bank_papers'").fetchone()
    if not row:
        return
    sql = row[0]
    compact = re.sub(r"\s+", "", sql).lower()
    if "check(source_type='zip')" not in compact and "check(question_count>0)" not in compact:
        return
    ddl = re.search(
        r"CREATE TABLE IF NOT EXISTS system_bank_papers\((.*?)\);", schema, re.S).group(1)
    old_cols = [info[1] for info in db.execute("PRAGMA table_info(system_bank_papers)")]
    known = set(re.findall(r"^\s+(\w+)\s+", ddl, re.M))
    if set(old_cols) - known:
        raise RuntimeError("系统题库包含未知字段，已保留原表；请先核对数据库迁移")
    db.execute("SAVEPOINT bank_pdf_schema")
    try:
        db.execute(f"CREATE TABLE system_bank_papers_pdf_migration({ddl})")
        columns = ",".join(f'"{name}"' for name in old_cols)
        db.execute(
            f"INSERT INTO system_bank_papers_pdf_migration({columns}) "
            f"SELECT {columns} FROM system_bank_papers")
        db.execute("DROP TABLE system_bank_papers")
        db.execute("ALTER TABLE system_bank_papers_pdf_migration "
                   "RENAME TO system_bank_papers")
        db.execute("CREATE INDEX idx_system_bank_tree "
                   "ON system_bank_papers(subject,year,exam_type)")
        db.execute("RELEASE bank_pdf_schema")
    except BaseException:
        db.execute("ROLLBACK TO bank_pdf_schema")
        db.execute("RELEASE bank_pdf_schema")
        raise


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
