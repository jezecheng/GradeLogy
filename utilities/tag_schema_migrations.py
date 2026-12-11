"""Versioned tag catalog and source-link schema initialization."""


def ensure_tag_sync_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS tags(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tag TEXT NOT NULL UNIQUE,
        category TEXT NOT NULL DEFAULT '',
        ref_count INTEGER NOT NULL DEFAULT 0,
        graph_node_id INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tags_refcount ON tags(ref_count DESC)")
    db.execute("""CREATE TABLE IF NOT EXISTS tag_aliases(
        alias TEXT NOT NULL,
        tag_id INTEGER NOT NULL,
        category TEXT NOT NULL DEFAULT '',
        subject TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(alias,tag_id,category,subject))""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tag_alias_lookup "
               "ON tag_aliases(alias,category,subject)")
    db.execute("""CREATE TABLE IF NOT EXISTS tag_cooccurrence(
        tag_a TEXT NOT NULL,
        tag_b TEXT NOT NULL,
        co_count INTEGER NOT NULL DEFAULT 0,
        tag_a_freq INTEGER NOT NULL DEFAULT 0,
        tag_b_freq INTEGER NOT NULL DEFAULT 0,
        source_count INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(tag_a,tag_b))""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tag_cooccurrence_a "
               "ON tag_cooccurrence(tag_a,co_count DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tag_cooccurrence_b "
               "ON tag_cooccurrence(tag_b,co_count DESC)")

    columns = {row[1] for row in db.execute("PRAGMA table_info(question_tags)")}
    if columns:
        for name, ddl in (("exam_id", "INTEGER DEFAULT 0"),
                          ("tag_id", "INTEGER DEFAULT 0")):
            if name not in columns:
                db.execute(f"ALTER TABLE question_tags ADD COLUMN {name} {ddl}")
                columns.add(name)
        db.execute("CREATE INDEX IF NOT EXISTS idx_question_tags_exam "
                   "ON question_tags(exam_id) WHERE exam_id<>0")
        db.execute("CREATE INDEX IF NOT EXISTS idx_question_tags_tag_id "
                   "ON question_tags(tag_id) WHERE tag_id>0")

    bank_columns = {row[1] for row in
                    db.execute("PRAGMA table_info(system_bank_question_tags)")}
    if bank_columns:
        if "tag_id" not in bank_columns:
            db.execute("ALTER TABLE system_bank_question_tags ADD COLUMN tag_id INTEGER DEFAULT 0")
        db.execute("CREATE INDEX IF NOT EXISTS idx_system_bank_tags_tag_id "
                   "ON system_bank_question_tags(tag_id) WHERE tag_id>0")
