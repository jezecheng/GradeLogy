"""Forward-only additive migrations for graph build/recovery state."""


def add_build_recovery_state(db):
    operations = {row[1] for row in db.execute("PRAGMA table_info(ai_operations)")}
    for column, ddl in (("material_id", "INTEGER"),
                        ("resource_key", "TEXT DEFAULT ''")):
        if column not in operations:
            db.execute(f"ALTER TABLE ai_operations ADD COLUMN {column} {ddl}")
            operations.add(column)

    usage = {row[1] for row in db.execute("PRAGMA table_info(ai_usage_events)")}
    if "chunk_id" not in usage:
        db.execute("ALTER TABLE ai_usage_events ADD COLUMN chunk_id INTEGER")
        usage.add("chunk_id")

    materials = {row[1] for row in db.execute("PRAGMA table_info(kg_materials)")}
    for column, ddl in (("started_at", "TEXT"), ("finished_at", "TEXT"),
                        ("archived_at", "TEXT DEFAULT ''")):
        if column not in materials:
            db.execute(f"ALTER TABLE kg_materials ADD COLUMN {column} {ddl}")
            materials.add(column)

    chunks = {row[1] for row in db.execute("PRAGMA table_info(kg_chunks)")}
    for column, ddl in (("status", "TEXT NOT NULL DEFAULT 'pending'"),
                        ("error", "TEXT DEFAULT ''"),
                        ("extraction_json", "TEXT DEFAULT ''"),
                        ("started_at", "TEXT"), ("finished_at", "TEXT")):
        if column not in chunks:
            db.execute(f"ALTER TABLE kg_chunks ADD COLUMN {column} {ddl}")
            chunks.add(column)

    audits = {row[1] for row in db.execute("PRAGMA table_info(kg_audits)")}
    if "operation_id" not in audits:
        db.execute("ALTER TABLE kg_audits ADD COLUMN operation_id INTEGER")

    dedup_runs = {row[1] for row in db.execute("PRAGMA table_info(kg_dedup_runs)")}
    for column, ddl in (("plan", "TEXT DEFAULT '[]'"),
                        ("progress", "TEXT DEFAULT '{}'"),
                        ("graph_sig", "TEXT DEFAULT ''"),
                        ("started_at", "TEXT"), ("finished_at", "TEXT")):
        if column not in dedup_runs:
            db.execute(f"ALTER TABLE kg_dedup_runs ADD COLUMN {column} {ddl}")
            dedup_runs.add(column)

    db.execute("CREATE INDEX IF NOT EXISTS idx_ai_operations_material "
               "ON ai_operations(material_id,id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_ai_usage_chunk "
               "ON ai_usage_events(chunk_id,id)")
    db.execute("""CREATE TABLE IF NOT EXISTS ai_task_eta(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        operation_type TEXT NOT NULL,
        subject TEXT DEFAULT '',
        model TEXT DEFAULT '',
        pdf_pages INTEGER DEFAULT 0,
        question_count INTEGER DEFAULT 0,
        duration_seconds REAL NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_ai_task_eta_lookup "
               "ON ai_task_eta(operation_type,subject,model)")
