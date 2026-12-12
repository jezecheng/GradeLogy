"""Empty, versioned canonical-tag storage; deliberately performs no backfill."""


def ensure_canonical_tag_schema(db):
    """Create additive catalog/review tables without reading or rewriting raw tags."""
    db.execute("""CREATE TABLE IF NOT EXISTS canonical_tag_catalog_versions(
        subject TEXT NOT NULL,
        version TEXT NOT NULL,
        catalog_sha256 TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'draft'
            CHECK(status IN ('draft','review','approved','retired')),
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        approved_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        approved_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(subject,version),
        CHECK(status<>'approved' OR (approved_by IS NOT NULL AND approved_at<>'')))""")
    db.execute("""CREATE TABLE IF NOT EXISTS canonical_tag_entries(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        canonical_id TEXT NOT NULL,
        subject TEXT NOT NULL,
        dimension TEXT NOT NULL
            CHECK(dimension IN ('question_format','concept','method','collocation','misconception')),
        label TEXT NOT NULL,
        parent_id TEXT DEFAULT NULL,
        score_eligible INTEGER NOT NULL DEFAULT 0 CHECK(score_eligible IN (0,1)),
        definition TEXT NOT NULL DEFAULT '',
        catalog_version TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','approved','retired')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(canonical_id,subject,catalog_version),
        UNIQUE(canonical_id,subject,dimension,catalog_version),
        UNIQUE(subject,dimension,label,catalog_version),
        FOREIGN KEY(subject,catalog_version)
            REFERENCES canonical_tag_catalog_versions(subject,version) ON DELETE RESTRICT,
        FOREIGN KEY(parent_id,subject,dimension,catalog_version)
            REFERENCES canonical_tag_entries(canonical_id,subject,dimension,catalog_version) ON DELETE RESTRICT,
        CHECK(dimension='concept' OR score_eligible=0))""")
    db.execute("""CREATE TABLE IF NOT EXISTS canonical_tag_aliases(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT NOT NULL,
        dimension TEXT NOT NULL
            CHECK(dimension IN ('question_format','concept','method','collocation','misconception')),
        alias TEXT NOT NULL,
        normalized_alias TEXT NOT NULL,
        canonical_id TEXT NOT NULL,
        catalog_version TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending_review'
            CHECK(status IN ('pending_review','approved','rejected','retired')),
        evidence TEXT NOT NULL DEFAULT '',
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        reviewer_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        reviewed_at TEXT NOT NULL DEFAULT '',
        FOREIGN KEY(subject,catalog_version)
            REFERENCES canonical_tag_catalog_versions(subject,version) ON DELETE RESTRICT,
        FOREIGN KEY(canonical_id,subject,dimension,catalog_version)
            REFERENCES canonical_tag_entries(canonical_id,subject,dimension,catalog_version) ON DELETE RESTRICT,
        CHECK(status<>'approved' OR
              (reviewer_id IS NOT NULL AND reviewed_at<>'' AND TRIM(evidence)<>'')))""")
    db.execute("""CREATE TABLE IF NOT EXISTS system_bank_canonical_tag_assignments(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT NOT NULL,
        question_id INTEGER NOT NULL REFERENCES system_bank_questions(id) ON DELETE CASCADE,
        source_key TEXT NOT NULL,
        part_key TEXT NOT NULL,
        raw_tag TEXT NOT NULL,
        raw_category TEXT NOT NULL DEFAULT '',
        tag_role TEXT NOT NULL
            CHECK(tag_role IN ('question_format','concept','method','collocation','misconception')),
        canonical_id TEXT DEFAULT NULL,
        catalog_version TEXT NOT NULL,
        source_revision TEXT NOT NULL,
        confidence REAL CHECK(confidence IS NULL OR (confidence>=0 AND confidence<=1)),
        evidence_quote TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'pending_review'
            CHECK(state IN ('pending_review','approved','rejected','unmapped')),
        reviewer_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        reviewed_at TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(question_id,part_key,raw_tag,raw_category,tag_role,source_revision,catalog_version),
        FOREIGN KEY(subject,catalog_version)
            REFERENCES canonical_tag_catalog_versions(subject,version) ON DELETE RESTRICT,
        FOREIGN KEY(canonical_id,subject,tag_role,catalog_version)
            REFERENCES canonical_tag_entries(canonical_id,subject,dimension,catalog_version) ON DELETE RESTRICT,
        CHECK(state<>'approved' OR
              (canonical_id IS NOT NULL AND reviewer_id IS NOT NULL
               AND reviewed_at<>'' AND TRIM(evidence_quote)<>'')))""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_canonical_tag_entries_lookup "
               "ON canonical_tag_entries(subject,dimension,status,label)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_canonical_tag_alias_lookup "
               "ON canonical_tag_aliases(subject,dimension,normalized_alias,status)")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_canonical_tag_alias_approved "
               "ON canonical_tag_aliases(subject,dimension,normalized_alias) WHERE status='approved'")
    db.execute("CREATE INDEX IF NOT EXISTS idx_bank_canonical_assignments_source "
               "ON system_bank_canonical_tag_assignments(question_id,part_key,source_revision)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_bank_canonical_assignments_lift "
               "ON system_bank_canonical_tag_assignments(subject,canonical_id,state)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_canonical_tag_catalog_status "
               "ON canonical_tag_catalog_versions(subject,status,version)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS canonical_tag_entry_approval_insert
        BEFORE INSERT ON canonical_tag_entries
        WHEN NEW.status='approved' AND NOT EXISTS(
            SELECT 1 FROM canonical_tag_catalog_versions v
            WHERE v.subject=NEW.subject AND v.version=NEW.catalog_version AND v.status='approved')
        BEGIN SELECT RAISE(ABORT,'目录版本必须先经审核批准'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS canonical_tag_entry_approval_update
        BEFORE UPDATE OF status,subject,catalog_version ON canonical_tag_entries
        WHEN NEW.status='approved' AND NOT EXISTS(
            SELECT 1 FROM canonical_tag_catalog_versions v
            WHERE v.subject=NEW.subject AND v.version=NEW.catalog_version AND v.status='approved')
        BEGIN SELECT RAISE(ABORT,'目录版本必须先经审核批准'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS canonical_tag_alias_approval_insert
        BEFORE INSERT ON canonical_tag_aliases
        WHEN NEW.status='approved' AND NOT EXISTS(
            SELECT 1 FROM canonical_tag_catalog_versions v
            JOIN canonical_tag_entries e ON e.subject=v.subject AND e.catalog_version=v.version
            WHERE v.subject=NEW.subject AND v.version=NEW.catalog_version AND v.status='approved'
              AND e.canonical_id=NEW.canonical_id AND e.dimension=NEW.dimension AND e.status='approved')
        BEGIN SELECT RAISE(ABORT,'alias 目标和目录版本必须先经审核批准'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS canonical_tag_alias_approval_update
        BEFORE UPDATE OF status,subject,dimension,canonical_id,catalog_version ON canonical_tag_aliases
        WHEN NEW.status='approved' AND NOT EXISTS(
            SELECT 1 FROM canonical_tag_catalog_versions v
            JOIN canonical_tag_entries e ON e.subject=v.subject AND e.catalog_version=v.version
            WHERE v.subject=NEW.subject AND v.version=NEW.catalog_version AND v.status='approved'
              AND e.canonical_id=NEW.canonical_id AND e.dimension=NEW.dimension AND e.status='approved')
        BEGIN SELECT RAISE(ABORT,'alias 目标和目录版本必须先经审核批准'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS canonical_tag_assignment_approval_insert
        BEFORE INSERT ON system_bank_canonical_tag_assignments
        WHEN NEW.state='approved' AND NOT EXISTS(
            SELECT 1 FROM canonical_tag_catalog_versions v
            JOIN canonical_tag_entries e ON e.subject=v.subject AND e.catalog_version=v.version
            WHERE v.subject=NEW.subject AND v.version=NEW.catalog_version AND v.status='approved'
              AND e.canonical_id=NEW.canonical_id AND e.dimension=NEW.tag_role AND e.status='approved')
        BEGIN SELECT RAISE(ABORT,'考点映射的目标和目录版本必须先经审核批准'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS canonical_tag_assignment_approval_update
        BEFORE UPDATE OF state,subject,tag_role,canonical_id,catalog_version
        ON system_bank_canonical_tag_assignments
        WHEN NEW.state='approved' AND NOT EXISTS(
            SELECT 1 FROM canonical_tag_catalog_versions v
            JOIN canonical_tag_entries e ON e.subject=v.subject AND e.catalog_version=v.version
            WHERE v.subject=NEW.subject AND v.version=NEW.catalog_version AND v.status='approved'
              AND e.canonical_id=NEW.canonical_id AND e.dimension=NEW.tag_role AND e.status='approved')
        BEGIN SELECT RAISE(ABORT,'考点映射的目标和目录版本必须先经审核批准'); END""")
    db.execute("""CREATE VIEW IF NOT EXISTS canonical_tag_reviewed_concept_assignments AS
        SELECT a.id AS assignment_id,a.subject,a.question_id,a.source_key,a.part_key,
               a.canonical_id,a.tag_role,a.catalog_version,a.source_revision,a.confidence,
               a.evidence_quote,a.reviewer_id,a.reviewed_at
        FROM system_bank_canonical_tag_assignments a
        JOIN canonical_tag_catalog_versions v ON v.subject=a.subject AND v.version=a.catalog_version
        JOIN canonical_tag_entries e ON e.canonical_id=a.canonical_id AND e.subject=a.subject
             AND e.dimension=a.tag_role AND e.catalog_version=a.catalog_version
        WHERE a.state='approved' AND a.tag_role='concept' AND e.score_eligible=1
             AND e.status='approved' AND v.status='approved'
             AND NOT EXISTS(SELECT 1 FROM canonical_tag_entries child
                            WHERE child.subject=e.subject AND child.catalog_version=e.catalog_version
                              AND child.parent_id=e.canonical_id)""")


def ensure_canonical_tag_suggestion_schema(db):
    """Store model-ranked candidates and append-only teacher decisions separately."""
    db.execute("""CREATE TABLE IF NOT EXISTS system_bank_canonical_tag_suggestions(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        assignment_id INTEGER NOT NULL
            REFERENCES system_bank_canonical_tag_assignments(id) ON DELETE CASCADE,
        subject TEXT NOT NULL,
        catalog_version TEXT NOT NULL,
        suggestion_kind TEXT NOT NULL DEFAULT 'candidate'
            CHECK(suggestion_kind IN ('candidate','new_concept','no_match')),
        candidate_id TEXT DEFAULT NULL,
        candidate_dimension TEXT NOT NULL
            CHECK(candidate_dimension IN ('question_format','concept','method','collocation','misconception')),
        candidate_label TEXT NOT NULL DEFAULT '',
        confidence REAL CHECK(confidence IS NULL OR (confidence>=0 AND confidence<=1)),
        evidence_quote TEXT NOT NULL DEFAULT '',
        rationale TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        prompt_version TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending','accepted','rejected','superseded')),
        generated_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        reviewer_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        reviewed_at TEXT NOT NULL DEFAULT '',
        FOREIGN KEY(subject,catalog_version)
            REFERENCES canonical_tag_catalog_versions(subject,version) ON DELETE RESTRICT,
        FOREIGN KEY(candidate_id,subject,candidate_dimension,catalog_version)
            REFERENCES canonical_tag_entries(canonical_id,subject,dimension,catalog_version) ON DELETE RESTRICT,
        CHECK((suggestion_kind='candidate' AND candidate_id IS NOT NULL)
           OR (suggestion_kind='new_concept' AND candidate_id IS NULL AND TRIM(candidate_label)<>'')
           OR (suggestion_kind='no_match' AND candidate_id IS NULL)),
        CHECK(status<>'accepted' OR (reviewer_id IS NOT NULL AND reviewed_at<>'')))""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_bank_tag_suggestions_queue "
               "ON system_bank_canonical_tag_suggestions(status,assignment_id,confidence DESC)")
    db.execute("""CREATE TABLE IF NOT EXISTS canonical_tag_assignment_reviews(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        assignment_id INTEGER NOT NULL
            REFERENCES system_bank_canonical_tag_assignments(id) ON DELETE CASCADE,
        suggestion_id INTEGER REFERENCES system_bank_canonical_tag_suggestions(id) ON DELETE SET NULL,
        reviewer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        decision TEXT NOT NULL CHECK(decision IN ('approve','reject','unmapped','propose_new')),
        target_id TEXT DEFAULT NULL,
        target_dimension TEXT NOT NULL DEFAULT ''
            CHECK(target_dimension IN ('','question_format','concept','method','collocation','misconception')),
        evidence_quote TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_canonical_tag_reviews_assignment "
               "ON canonical_tag_assignment_reviews(assignment_id,id)")
