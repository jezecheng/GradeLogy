"""Schema migrations for saved student-variant practice attempts."""


def create_student_practice_attempts(db):
    """Create the durable attempt store and its lookup indexes idempotently."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS student_variant_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            variant_id INTEGER NOT NULL REFERENCES student_variant_questions(id)
                ON DELETE CASCADE,
            idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            answer_text TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued'
                CHECK(status IN ('queued','running','completed','failed')),
            verdict TEXT NOT NULL DEFAULT ''
                CHECK(verdict IN ('','correct','partially_correct','incorrect','uncertain')),
            confidence REAL DEFAULT NULL
                CHECK(confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
            score REAL DEFAULT NULL
                CHECK(score IS NULL OR (score >= 0 AND score <= 100)),
            feedback_json TEXT NOT NULL DEFAULT 'null',
            error_code TEXT NOT NULL DEFAULT '',
            operation_id INTEGER DEFAULT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            started_at TEXT DEFAULT NULL,
            completed_at TEXT DEFAULT NULL,
            UNIQUE(student_id,idempotency_key)
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_variant_attempt_owner_variant_created "
        "ON student_variant_attempts(student_id,variant_id,created_at)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_variant_attempt_owner_status_created "
        "ON student_variant_attempts(student_id,status,created_at)")


def create_student_practice_error_events(db):
    """Store student-reviewed personal error candidates separately from grades."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS student_practice_error_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            attempt_id INTEGER NOT NULL REFERENCES student_variant_attempts(id)
                ON DELETE CASCADE,
            variant_id INTEGER NOT NULL REFERENCES student_variant_questions(id)
                ON DELETE CASCADE,
            subject TEXT NOT NULL DEFAULT '',
            question_type TEXT NOT NULL DEFAULT '',
            concepts_json TEXT NOT NULL DEFAULT '[]',
            source_type TEXT NOT NULL DEFAULT '',
            source_record_id INTEGER,
            category TEXT NOT NULL DEFAULT 'unclassified'
                CHECK(category IN ('unclassified','concept_gap','misread','method',
                                   'calculation','language','careless','other')),
            candidate_text TEXT NOT NULL DEFAULT '',
            student_text TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending','confirmed','dismissed')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            confirmed_at TEXT DEFAULT NULL,
            dismissed_at TEXT DEFAULT NULL,
            UNIQUE(student_id,attempt_id)
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_practice_error_owner_status_created "
        "ON student_practice_error_events(student_id,status,created_at)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_practice_error_owner_concept "
        "ON student_practice_error_events(student_id,subject,question_type,category)")
