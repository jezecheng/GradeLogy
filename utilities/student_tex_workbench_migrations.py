"""Additive schema helper for the student TeX Workbench (migration v28).

This helper is deliberately not registered in the shared migration registry;
the application migration coordinator owns that integration point.
"""


STUDENT_TEX_WORKBENCH_MIGRATION_VERSION = 28


def create_student_tex_workbench_v28(db):
    """Create the Workbench project metadata and file tables idempotently."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS student_tex_workbench_projects (
            id TEXT PRIMARY KEY,
            owner_id INTEGER NOT NULL,
            contract_version INTEGER NOT NULL,
            title TEXT NOT NULL,
            subject TEXT NOT NULL,
            source_manifest_json TEXT NOT NULL,
            group_order_json TEXT NOT NULL,
            engine TEXT NOT NULL,
            texlive_version TEXT NOT NULL,
            package_manifest_json TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1 CHECK(revision >= 1),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS student_tex_workbench_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL REFERENCES student_tex_workbench_projects(id)
                ON DELETE CASCADE,
            owner_id INTEGER NOT NULL,
            file_name TEXT NOT NULL,
            text_content TEXT,
            storage_path TEXT,
            mime_type TEXT NOT NULL DEFAULT '',
            content_hash TEXT NOT NULL DEFAULT '',
            editable INTEGER NOT NULL DEFAULT 0 CHECK(editable IN (0,1)),
            revision INTEGER NOT NULL DEFAULT 1 CHECK(revision >= 1),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(project_id,file_name),
            CHECK((text_content IS NOT NULL AND storage_path IS NULL) OR
                  (text_content IS NULL AND storage_path IS NOT NULL))
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_tex_workbench_owner_updated "
        "ON student_tex_workbench_projects(owner_id,updated_at,id)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_tex_workbench_files_owner "
        "ON student_tex_workbench_files(owner_id,project_id,file_name)")
