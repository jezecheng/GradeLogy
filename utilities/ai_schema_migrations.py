"""Forward-only additive migrations for AI operation/usage diagnostics."""


def add_operation_usage_columns(db):
    operation_columns = {row[1] for row in db.execute(
        "PRAGMA table_info(ai_operations)")}
    for column, ddl in (
            ("result_json", "TEXT DEFAULT ''"),
            ("debug_error", "TEXT DEFAULT ''"),
            ("progress_log", "TEXT DEFAULT ''"),
            ("metadata_json", "TEXT DEFAULT ''"),
            ("exam_id", "INTEGER")):
        if column not in operation_columns:
            db.execute(f"ALTER TABLE ai_operations ADD COLUMN {column} {ddl}")
            operation_columns.add(column)
    db.execute("CREATE INDEX IF NOT EXISTS idx_ai_operations_exam "
               "ON ai_operations(exam_id)")

    usage_columns = {row[1] for row in db.execute(
        "PRAGMA table_info(ai_usage_events)")}
    for column, ddl in (
            ("request_kind", "TEXT DEFAULT ''"), ("stage", "TEXT DEFAULT ''"),
            ("call_index", "INTEGER"), ("http_status", "INTEGER"),
            ("request_path", "TEXT DEFAULT ''"), ("response_path", "TEXT DEFAULT ''"),
            ("request_size", "INTEGER"), ("response_size", "INTEGER"),
            ("request_sha256", "TEXT DEFAULT ''"),
            ("response_sha256", "TEXT DEFAULT ''"),
            ("debug_json", "TEXT DEFAULT ''"), ("debug_error", "TEXT DEFAULT ''")):
        if column not in usage_columns:
            db.execute(f"ALTER TABLE ai_usage_events ADD COLUMN {column} {ddl}")
            usage_columns.add(column)
    db.execute("CREATE INDEX IF NOT EXISTS idx_ai_usage_call "
               "ON ai_usage_events(operation_id,call_index,attempt)")
