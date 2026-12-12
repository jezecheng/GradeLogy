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


def ensure_english_bulk_tag_schema(db):
    """Store silent part-level tag generation and label-level dedup decisions."""
    db.execute("""CREATE TABLE IF NOT EXISTS english_tag_generation_batches(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT NOT NULL DEFAULT '英语',
        catalog_version TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued'
            CHECK(status IN ('queued','running','completed','partial','failed')),
        model TEXT NOT NULL DEFAULT '',
        prompt_version TEXT NOT NULL,
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        total_parts INTEGER NOT NULL DEFAULT 0,
        processed_parts INTEGER NOT NULL DEFAULT 0,
        generated_assignments INTEGER NOT NULL DEFAULT 0,
        skipped_listening INTEGER NOT NULL DEFAULT 0,
        skipped_writing INTEGER NOT NULL DEFAULT 0,
        failed_mothers INTEGER NOT NULL DEFAULT 0,
        error TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        started_at TEXT NOT NULL DEFAULT '',
        finished_at TEXT NOT NULL DEFAULT '',
        FOREIGN KEY(subject,catalog_version)
            REFERENCES canonical_tag_catalog_versions(subject,version) ON DELETE RESTRICT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS english_generated_tag_parts(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT NOT NULL DEFAULT '英语',
        question_id INTEGER NOT NULL REFERENCES system_bank_questions(id) ON DELETE CASCADE,
        source_key TEXT NOT NULL,
        part_key TEXT NOT NULL,
        source_revision TEXT NOT NULL,
        catalog_version TEXT NOT NULL,
        batch_id INTEGER NOT NULL REFERENCES english_tag_generation_batches(id) ON DELETE RESTRICT,
        grammar_focus TEXT NOT NULL DEFAULT '',
        sentence_structure TEXT NOT NULL DEFAULT '',
        question_format TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        prompt_version TEXT NOT NULL,
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(question_id,part_key,source_revision,catalog_version),
        FOREIGN KEY(subject,catalog_version)
            REFERENCES canonical_tag_catalog_versions(subject,version) ON DELETE RESTRICT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS english_generated_tags(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT NOT NULL DEFAULT '英语',
        catalog_version TEXT NOT NULL,
        dimension TEXT NOT NULL
            CHECK(dimension IN ('grammar','sentence_structure','question_format','method')),
        label TEXT NOT NULL,
        normalized_label TEXT NOT NULL,
        definition TEXT NOT NULL DEFAULT '',
        canonical_id TEXT DEFAULT NULL,
        canonical_dimension TEXT NOT NULL DEFAULT '',
        dedup_status TEXT NOT NULL DEFAULT 'pending_dedup'
            CHECK(dedup_status IN ('pending_dedup','distinct','merged','rejected')),
        merged_into_tag_id INTEGER REFERENCES english_generated_tags(id) ON DELETE RESTRICT,
        reviewer_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        reviewed_at TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(subject,catalog_version,dimension,normalized_label),
        FOREIGN KEY(subject,catalog_version)
            REFERENCES canonical_tag_catalog_versions(subject,version) ON DELETE RESTRICT,
        FOREIGN KEY(canonical_id,subject,canonical_dimension,catalog_version)
            REFERENCES canonical_tag_entries(canonical_id,subject,dimension,catalog_version) ON DELETE RESTRICT,
        CHECK((canonical_id IS NULL AND canonical_dimension='') OR
              (canonical_id IS NOT NULL AND canonical_dimension IN ('concept','question_format','method'))),
        CHECK((dedup_status='merged' AND merged_into_tag_id IS NOT NULL) OR
              (dedup_status<>'merged' AND merged_into_tag_id IS NULL)),
        CHECK(dedup_status NOT IN ('distinct','merged') OR (reviewer_id IS NOT NULL AND reviewed_at<>'')))""")
    db.execute("""CREATE TABLE IF NOT EXISTS english_generated_tag_assignments(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        part_analysis_id INTEGER NOT NULL
            REFERENCES english_generated_tag_parts(id) ON DELETE CASCADE,
        tag_id INTEGER NOT NULL REFERENCES english_generated_tags(id) ON DELETE RESTRICT,
        confidence REAL NOT NULL CHECK(confidence>=0 AND confidence<=1),
        evidence_quote TEXT NOT NULL,
        rationale TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(part_analysis_id,tag_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS english_generated_tag_reviews(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tag_id INTEGER NOT NULL REFERENCES english_generated_tags(id) ON DELETE CASCADE,
        reviewer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        decision TEXT NOT NULL CHECK(decision IN ('distinct','merge','reject')),
        target_tag_id INTEGER REFERENCES english_generated_tags(id) ON DELETE RESTRICT,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CHECK((decision='merge' AND target_tag_id IS NOT NULL) OR
              (decision<>'merge' AND target_tag_id IS NULL)))""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_english_tag_batches_status "
               "ON english_tag_generation_batches(status,id DESC)")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_english_tag_batch_one_active "
               "ON english_tag_generation_batches(subject,catalog_version) "
               "WHERE status IN ('queued','running')")
    # Question formats are metadata, not reviewable knowledge-point labels.
    db.execute("""UPDATE english_generated_tags SET dedup_status='rejected',
        updated_at=CURRENT_TIMESTAMP WHERE dimension='question_format'
        AND dedup_status='pending_dedup'""")
    # The task queue is process-local. After a container restart, any persisted
    # queued/running batch has no worker; per-mother commits make it safe to resume.
    db.execute("""UPDATE english_tag_generation_batches SET status='partial',
        finished_at=CURRENT_TIMESTAMP,
        error=CASE WHEN TRIM(error)='' THEN '服务重启中断了后台任务；已完成母题保留，可续跑剩余小问'
                   ELSE error || char(10) || '服务重启中断了后台任务；可续跑剩余小问' END
        WHERE status IN ('queued','running') AND finished_at=''""")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_operations'").fetchone():
        db.execute("""UPDATE ai_operations SET status='failed',finished_at=CURRENT_TIMESTAMP,
            error=CASE WHEN TRIM(COALESCE(error,''))='' THEN '服务重启中断了母题批量标签任务；已完成母题结果保留'
                       ELSE error || ' | 服务重启中断了母题批量标签任务' END
            WHERE operation_type='english_bulk_tag_generation' AND status IN ('queued','running')""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_english_tag_parts_source "
               "ON english_generated_tag_parts(question_id,part_key,source_revision)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_english_generated_tags_dedup "
               "ON english_generated_tags(catalog_version,dedup_status,dimension,normalized_label)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_english_generated_assignments_tag "
               "ON english_generated_tag_assignments(tag_id,part_analysis_id)")
    db.execute("""CREATE VIEW IF NOT EXISTS english_generated_reviewed_concept_assignments AS
        SELECT a.id AS assignment_id,p.subject,p.question_id,p.source_key,p.part_key,
               t.canonical_id,t.canonical_dimension AS tag_role,p.catalog_version,
               p.source_revision,a.confidence,a.evidence_quote,t.reviewer_id,t.reviewed_at
        FROM english_generated_tag_assignments a
        JOIN english_generated_tag_parts p ON p.id=a.part_analysis_id
        JOIN english_generated_tags t ON t.id=a.tag_id
        JOIN canonical_tag_catalog_versions v ON v.subject=t.subject AND v.version=t.catalog_version
        JOIN canonical_tag_entries e ON e.canonical_id=t.canonical_id AND e.subject=t.subject
          AND e.dimension=t.canonical_dimension AND e.catalog_version=t.catalog_version
        WHERE t.dedup_status='distinct' AND t.canonical_dimension='concept'
          AND t.canonical_id IS NOT NULL AND t.subject='英语' AND v.status='approved'
          AND e.status='approved' AND e.score_eligible=1
          AND NOT EXISTS(SELECT 1 FROM canonical_tag_entries child
                         WHERE child.subject=e.subject AND child.catalog_version=e.catalog_version
                           AND child.parent_id=e.canonical_id)
        UNION ALL
        SELECT a.id AS assignment_id,p.subject,p.question_id,p.source_key,p.part_key,
               target.canonical_id,target.canonical_dimension AS tag_role,p.catalog_version,
               p.source_revision,a.confidence,a.evidence_quote,target.reviewer_id,target.reviewed_at
        FROM english_generated_tag_assignments a
        JOIN english_generated_tag_parts p ON p.id=a.part_analysis_id
        JOIN english_generated_tags t ON t.id=a.tag_id AND t.dedup_status='merged'
        JOIN english_generated_tags target ON target.id=t.merged_into_tag_id
          AND target.dedup_status='distinct'
        JOIN canonical_tag_catalog_versions v ON v.subject=target.subject AND v.version=target.catalog_version
        JOIN canonical_tag_entries e ON e.canonical_id=target.canonical_id AND e.subject=target.subject
          AND e.dimension=target.canonical_dimension AND e.catalog_version=target.catalog_version
        WHERE target.canonical_dimension='concept' AND target.canonical_id IS NOT NULL
          AND target.subject='英语' AND v.status='approved' AND e.status='approved'
          AND e.score_eligible=1
          AND NOT EXISTS(SELECT 1 FROM canonical_tag_entries child
                         WHERE child.subject=e.subject AND child.catalog_version=e.catalog_version
                           AND child.parent_id=e.canonical_id)""")


def ensure_english_tag_batch_paper_scope(db):
    """Make each manually launched generation batch target one system-bank paper."""
    columns={row[1] for row in db.execute("PRAGMA table_info(english_tag_generation_batches)")}
    if "paper_id" not in columns:
        # Keep the new nullable scope column independent of paper-table rebuilds;
        # the batch runner validates it against ready English source rows.
        db.execute("ALTER TABLE english_tag_generation_batches ADD COLUMN paper_id INTEGER")
    db.execute("CREATE INDEX IF NOT EXISTS idx_english_tag_batches_paper "
               "ON english_tag_generation_batches(paper_id,status,id DESC)")
