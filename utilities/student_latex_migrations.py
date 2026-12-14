"""Additive, intentionally unregistered schema helper for LaTeX compile jobs."""


STUDENT_LATEX_MIGRATION_VERSION = 29


def create_student_latex_v29(db):
    """Create private compile-job and project-local TeX-file tables."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS student_latex_compile_jobs (
            id TEXT PRIMARY KEY,
            owner_id INTEGER NOT NULL,
            project_id TEXT NOT NULL REFERENCES student_tex_workbench_projects(id)
                ON DELETE CASCADE,
            project_revision INTEGER NOT NULL CHECK(project_revision >= 1),
            source_sha256 TEXT NOT NULL,
            engine TEXT NOT NULL,
            texlive_version TEXT NOT NULL,
            package_profile TEXT NOT NULL,
            package_lock_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN
                ('queued','preparing','running','succeeded','failed','cancelled')),
            queued_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            started_at TEXT,
            finished_at TEXT,
            cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0,1)),
            artifact_name TEXT,
            pdf_sha256 TEXT,
            page_count INTEGER,
            duration_ms INTEGER CHECK(duration_ms IS NULL OR duration_ms >= 0),
            pdf_size_bytes INTEGER CHECK(pdf_size_bytes IS NULL OR pdf_size_bytes >= 0),
            error_code TEXT,
            log_summary TEXT NOT NULL DEFAULT ''
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS student_tex_workbench_local_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL REFERENCES student_tex_workbench_projects(id)
                ON DELETE CASCADE,
            owner_id INTEGER NOT NULL,
            file_name TEXT NOT NULL,
            content BLOB NOT NULL,
            content_hash TEXT NOT NULL,
            size_bytes INTEGER NOT NULL CHECK(size_bytes >= 0),
            revision INTEGER NOT NULL CHECK(revision >= 1),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(project_id,file_name)
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_latex_jobs_owner_queued "
        "ON student_latex_compile_jobs(owner_id,queued_at,id)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_latex_jobs_project "
        "ON student_latex_compile_jobs(project_id,owner_id,queued_at)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_tex_local_owner "
        "ON student_tex_workbench_local_files(project_id,owner_id,file_name)")
    # Keep this additive helper safe if a development database already has a
    # pre-release v29 table without the worker resource metadata columns.
    columns = {row[1] for row in db.execute(
        "PRAGMA table_info(student_latex_compile_jobs)").fetchall()}
    for column in ("duration_ms", "pdf_size_bytes"):
        if column not in columns:
            constraint = f" CHECK({column} IS NULL OR {column} >= 0)"
            db.execute(
                f"ALTER TABLE student_latex_compile_jobs ADD COLUMN {column} INTEGER{constraint}")
