"""Legacy name/layout migrations that must run before the current schema DDL."""


def rename_homeworks_to_lectures(db):
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    if "homeworks" in tables and "lectures" not in tables:
        db.execute("ALTER TABLE homeworks RENAME TO lectures")
    if "submissions" in tables:
        columns = {row[1] for row in db.execute("PRAGMA table_info(submissions)")}
        if "homework_id" in columns and "lecture_id" not in columns:
            db.execute("ALTER TABLE submissions RENAME COLUMN homework_id TO lecture_id")
