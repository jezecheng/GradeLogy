"""Forward-only migrations for standalone student-authored notebook entries."""


_MANUAL_QUESTION_COLUMNS = (
    ("difficulty", "TEXT NOT NULL DEFAULT ''", "''"),
    ("knowledge_tags_json", "TEXT NOT NULL DEFAULT '[]'", "'[]'"),
    ("method_tags_json", "TEXT NOT NULL DEFAULT '[]'", "'[]'"),
    ("core_method", "TEXT NOT NULL DEFAULT ''", "''"),
    ("student_work", "TEXT NOT NULL DEFAULT ''", "''"),
    ("work_assessment", "TEXT NOT NULL DEFAULT ''", "''"),
    ("assessment_note", "TEXT NOT NULL DEFAULT ''", "''"),
    ("subquestions_json", "TEXT NOT NULL DEFAULT '[]'", "'[]'"),
    ("image_analysis_id", "TEXT NOT NULL DEFAULT ''", "''"),
)

_BASE_COLUMNS = (
    "id", "student_id", "course_id", "subject", "source_no", "stem", "answer",
    "solution", "image_path", "status", "dismissed", "mastered_at", "created_at",
    "updated_at",
)

_NODE_TABLE_SQL = (
    "CREATE TABLE student_manual_question_nodes("
    "question_id INTEGER NOT NULL REFERENCES student_manual_wrong_questions(id) ON DELETE CASCADE,"
    "graph_id INTEGER NOT NULL REFERENCES knowledge_graphs(id) ON DELETE CASCADE,"
    "node_id INTEGER NOT NULL REFERENCES kg_nodes(id) ON DELETE CASCADE,"
    "relevance REAL NOT NULL DEFAULT 0,"
    "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,"
    "PRIMARY KEY(question_id,graph_id,node_id))"
)


def _table_exists(db, table):
    return bool(db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def make_manual_questions_standalone(db):
    """Allow personal entries without a course and add image-analysis metadata.

    Also carries the mother-question/sub-question structure (``subquestions_json``)
    so one entry can hold a multi-part question with per-part review marks.

    SQLite cannot drop NOT NULL in place. Rebuild the manual-entry table while
    preserving question IDs, existing rows, and any graph-node associations.
    """
    if not _table_exists(db, "student_manual_wrong_questions"):
        return False

    info = db.execute("PRAGMA table_info(student_manual_wrong_questions)").fetchall()
    columns = {row[1] for row in info}
    course_info = next((row for row in info if row[1] == "course_id"), None)
    needs_rebuild = not course_info or bool(course_info[3]) or any(
        name not in columns for name, _ddl, _fallback in _MANUAL_QUESTION_COLUMNS)

    if needs_rebuild:
        nodes = []
        if _table_exists(db, "student_manual_question_nodes"):
            nodes = [tuple(row) for row in db.execute(
                "SELECT question_id,graph_id,node_id,relevance,created_at "
                "FROM student_manual_question_nodes")]
            db.execute("DROP TABLE student_manual_question_nodes")

        db.execute("DROP INDEX IF EXISTS idx_student_manual_wrong_student")
        db.execute("DROP INDEX IF EXISTS idx_student_manual_image_analysis_id")
        old_table = "student_manual_wrong_questions_before_v30"
        if _table_exists(db, old_table):
            raise RuntimeError(f"迁移暂存表 {old_table} 已存在；为保护数据已停止重建")
        db.execute(f"ALTER TABLE student_manual_wrong_questions RENAME TO {old_table}")
        db.execute(
            "CREATE TABLE student_manual_wrong_questions("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,"
            "course_id INTEGER REFERENCES courses(id) ON DELETE CASCADE,"
            "subject TEXT NOT NULL,"
            "source_no TEXT NOT NULL DEFAULT '',"
            "stem TEXT NOT NULL,"
            "answer TEXT NOT NULL DEFAULT '',"
            "solution TEXT NOT NULL DEFAULT '',"
            "image_path TEXT NOT NULL DEFAULT '',"
            "difficulty TEXT NOT NULL DEFAULT '',"
            "knowledge_tags_json TEXT NOT NULL DEFAULT '[]',"
            "method_tags_json TEXT NOT NULL DEFAULT '[]',"
            "core_method TEXT NOT NULL DEFAULT '',"
            "student_work TEXT NOT NULL DEFAULT '',"
            "work_assessment TEXT NOT NULL DEFAULT '',"
            "assessment_note TEXT NOT NULL DEFAULT '',"
            "subquestions_json TEXT NOT NULL DEFAULT '[]',"
            "image_analysis_id TEXT NOT NULL DEFAULT '',"
            "status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','reviewed','mastered')),"
            "dismissed INTEGER NOT NULL DEFAULT 0,"
            "mastered_at TEXT DEFAULT NULL,"
            "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,"
            "updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )

        expressions = []
        for column in _BASE_COLUMNS:
            expressions.append(column if column in columns else {
                "id": "NULL", "course_id": "NULL", "source_no": "''", "answer": "''",
                "solution": "''", "image_path": "''", "status": "'open'",
                "dismissed": "0", "mastered_at": "NULL",
                "created_at": "CURRENT_TIMESTAMP", "updated_at": "CURRENT_TIMESTAMP",
            }.get(column, "''"))
        for name, _ddl, fallback in _MANUAL_QUESTION_COLUMNS:
            expressions.append(name if name in columns else fallback)
        target_columns = list(_BASE_COLUMNS) + [item[0] for item in _MANUAL_QUESTION_COLUMNS]
        db.execute(
            "INSERT INTO student_manual_wrong_questions (" + ",".join(target_columns) + ") "
            "SELECT " + ",".join(expressions) + f" FROM {old_table}")
        db.execute(f"DROP TABLE {old_table}")

        db.execute(_NODE_TABLE_SQL)
        if nodes:
            db.executemany(
                "INSERT INTO student_manual_question_nodes"
                "(question_id,graph_id,node_id,relevance,created_at) VALUES(?,?,?,?,?)",
                nodes)

    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_manual_wrong_student "
        "ON student_manual_wrong_questions(student_id,dismissed,created_at)")
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_student_manual_image_analysis_id "
        "ON student_manual_wrong_questions(student_id,image_analysis_id) "
        "WHERE image_analysis_id<>''")
    if _table_exists(db, "student_manual_question_nodes"):
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_student_manual_question_node "
            "ON student_manual_question_nodes(graph_id,node_id,question_id)")
    else:
        db.execute(_NODE_TABLE_SQL)
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_student_manual_question_node "
            "ON student_manual_question_nodes(graph_id,node_id,question_id)")
    return needs_rebuild
