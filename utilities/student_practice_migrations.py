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


def add_student_practice_error_card_lineage(db):
    """Add personal-card classification/provenance and private suggestion stages."""
    existing = {row[1] for row in db.execute("PRAGMA table_info(flashcard_notes)")}
    additions = (
        ("category", "TEXT NOT NULL DEFAULT 'unclassified' CHECK(category IN "
         "('unclassified','core_concept','formula_condition','solution_step',"
         "'common_mistake','vocabulary','strategy'))"),
        ("source_type", "TEXT NOT NULL DEFAULT ''"),
        ("source_id", "INTEGER DEFAULT NULL"),
        ("part_key", "TEXT NOT NULL DEFAULT ''"),
        ("source_hash", "TEXT NOT NULL DEFAULT ''"),
        ("source_snapshot_json", "TEXT NOT NULL DEFAULT '{}'"),
    )
    for name, definition in additions:
        if name not in existing:
            db.execute(f"ALTER TABLE flashcard_notes ADD COLUMN {name} {definition}")
            existing.add(name)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_flashcard_notes_lineage "
        "ON flashcard_notes(source_type,source_id,part_key)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_flashcard_notes_category "
        "ON flashcard_notes(category)")

    db.execute("""
        CREATE TABLE IF NOT EXISTS student_practice_card_suggestion_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            error_event_id INTEGER NOT NULL REFERENCES student_practice_error_events(id)
                ON DELETE CASCADE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_practice_card_suggestion_quota "
        "ON student_practice_card_suggestion_requests(student_id,error_event_id,created_at)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS student_practice_card_suggestion_stages (
            token_hash TEXT PRIMARY KEY,
            student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            session_id TEXT NOT NULL,
            error_event_id INTEGER NOT NULL REFERENCES student_practice_error_events(id)
                ON DELETE CASCADE,
            input_hash TEXT NOT NULL,
            candidate_hash TEXT NOT NULL,
            decisions_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_practice_card_stage_expiry "
        "ON student_practice_card_suggestion_stages(expires_at)")


def create_student_practice_variant_scheduler(db):
    """Create owner-scoped spaced-repetition state and review history."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS student_practice_variant_states (
            student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            variant_id INTEGER NOT NULL REFERENCES student_variant_questions(id)
                ON DELETE CASCADE,
            state TEXT NOT NULL DEFAULT 'new'
                CHECK(state IN ('new','learning','review','mastered','lapsed')),
            step INTEGER NOT NULL DEFAULT 0 CHECK(step >= 0),
            interval_days REAL NOT NULL DEFAULT 0 CHECK(interval_days >= 0),
            ease REAL NOT NULL DEFAULT 2.5 CHECK(ease >= 1.3),
            due_at INTEGER DEFAULT NULL,
            reps INTEGER NOT NULL DEFAULT 0 CHECK(reps >= 0),
            lapses INTEGER NOT NULL DEFAULT 0 CHECK(lapses >= 0),
            success_count INTEGER NOT NULL DEFAULT 0 CHECK(success_count >= 0),
            success_days INTEGER NOT NULL DEFAULT 0 CHECK(success_days >= 0),
            last_success_day INTEGER DEFAULT NULL,
            first_reviewed_at INTEGER DEFAULT NULL,
            last_reviewed_at INTEGER DEFAULT NULL,
            mastered_at INTEGER DEFAULT NULL,
            content_hash TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(student_id,variant_id)
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_practice_state_due "
        "ON student_practice_variant_states(student_id,state,due_at,variant_id)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS student_practice_variant_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            variant_id INTEGER NOT NULL REFERENCES student_variant_questions(id)
                ON DELETE CASCADE,
            rating TEXT NOT NULL CHECK(rating IN ('again','hard','good','easy')),
            state_before TEXT NOT NULL,
            state_after TEXT NOT NULL,
            interval_before REAL NOT NULL DEFAULT 0,
            interval_after REAL NOT NULL DEFAULT 0,
            content_hash TEXT NOT NULL,
            reviewed_at INTEGER NOT NULL
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_practice_reviews_owner_variant_time "
        "ON student_practice_variant_reviews(student_id,variant_id,reviewed_at,id)")
