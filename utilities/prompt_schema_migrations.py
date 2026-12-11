"""Forward-only prompt table constraint migrations."""

import re


_PROMPTS_DDL = """CREATE TABLE prompts(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    teacher_id INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    content TEXT DEFAULT '',
    is_default INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP)"""


def remove_prompt_kind_check(db):
    """Rebuild legacy constrained prompts while preserving rows and objects."""
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='prompts'").fetchone()
    if not row:
        return
    if not re.search(r"CHECK\s*\(\s*kind\s+IN\s*\(", row[0] or "", re.I):
        return

    objects = db.execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name='prompts' "
        "AND type IN ('index','trigger') AND sql IS NOT NULL").fetchall()
    sequence = db.execute(
        "SELECT seq FROM sqlite_sequence WHERE name='prompts'").fetchone()
    columns = ",".join('"' + item[1].replace('"', '""') + '"'
                       for item in db.execute("PRAGMA table_info(prompts)"))
    legacy_alter = db.execute("PRAGMA legacy_alter_table").fetchone()[0]
    db.execute("PRAGMA legacy_alter_table=ON")
    try:
        db.execute("SAVEPOINT prompt_kind_check")
        try:
            db.execute("CREATE TABLE prompts_kind_migration" +
                       _PROMPTS_DDL[_PROMPTS_DDL.index("("):])
            db.execute(f"INSERT INTO prompts_kind_migration({columns}) "
                       f"SELECT {columns} FROM prompts")
            db.execute("DROP TABLE prompts")
            db.execute("ALTER TABLE prompts_kind_migration RENAME TO prompts")
            for item in objects:
                db.execute(item[0])
            if sequence:
                db.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name='prompts'",
                           (sequence[0],))
            db.execute("RELEASE prompt_kind_check")
        except BaseException:
            db.execute("ROLLBACK TO prompt_kind_check")
            db.execute("RELEASE prompt_kind_check")
            raise
    finally:
        db.execute(f"PRAGMA legacy_alter_table={legacy_alter}")
