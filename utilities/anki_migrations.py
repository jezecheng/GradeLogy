"""Forward-only rebuilds for legacy Anki constraints."""

import re


def migrate_card_type_check(db, schema):
    """Expand the card-type CHECK while preserving rows, custom objects and IDs."""
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='anki_cards'").fetchone()
    if not row:
        return
    sql = row[0]
    pattern = r"CHECK\s*\(\s*card_type\s+IN\s*\(([^)]*)\)\s*\)"
    constraint = re.search(pattern, sql, re.I)
    if not constraint:
        return
    schema_constraint = re.search(pattern, schema, re.I)
    if not schema_constraint:
        raise RuntimeError("当前 Schema 缺少 anki_cards.card_type CHECK")
    expected = re.findall(r"'([^']+)'", schema_constraint.group(1))
    existing = set(re.findall(r"'([^']+)'", constraint.group(1)))
    missing = [name for name in expected if name not in existing]
    if not missing:
        return
    if db.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise RuntimeError("Anki 卡型迁移须使用关闭外键的初始化连接，以保留复习记录")
    sql = (sql[:constraint.end(1)] + "," + ",".join(f"'{name}'" for name in missing) +
           sql[constraint.end(1):])
    objects = db.execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name='anki_cards' "
        "AND type IN ('index','trigger') AND sql IS NOT NULL").fetchall()
    sequence = db.execute(
        "SELECT seq FROM sqlite_sequence WHERE name='anki_cards'").fetchone()
    columns = ",".join('"' + row[1].replace('"', '""') + '"'
                       for row in db.execute("PRAGMA table_info(anki_cards)"))
    legacy_alter = db.execute("PRAGMA legacy_alter_table").fetchone()[0]
    savepoint = "anki_card_types"
    db.execute(f"SAVEPOINT {savepoint}")
    try:
        # Preserve external object references while the parent table is rebuilt.
        db.execute("PRAGMA legacy_alter_table=ON")
        db.execute("CREATE TABLE anki_cards_type_migration" + sql[sql.index("("):])
        db.execute(f"INSERT INTO anki_cards_type_migration({columns}) "
                   f"SELECT {columns} FROM anki_cards")
        db.execute("DROP TABLE anki_cards")
        db.execute("ALTER TABLE anki_cards_type_migration RENAME TO anki_cards")
        for obj in objects:
            db.execute(obj[0])
        if sequence:
            db.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name='anki_cards'",
                       (sequence[0],))
        db.execute(f"RELEASE {savepoint}")
    except BaseException:
        db.execute(f"ROLLBACK TO {savepoint}")
        db.execute(f"RELEASE {savepoint}")
        raise
    finally:
        db.execute(f"PRAGMA legacy_alter_table={legacy_alter}")
