"""Old public Anki schemas are migrated using synthetic, isolated SQLite only."""
import re
import sqlite3

import pytest

import db as database
from utilities import anki


@pytest.fixture
def legacy_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    legacy_schema = re.sub(r",\s*'methodology_template','thematic_synthesis','cross_coupling'",
                           "", database.SCHEMA)
    db.executescript(legacy_schema)
    db.executescript("""
        INSERT INTO users(id,username,password_hash,display_name,role) VALUES
          (1,'synthetic_teacher','not-a-password','合成老师','teacher'),
          (2,'synthetic_student','not-a-password','合成学生','student');
        INSERT INTO knowledge_graphs(id,subject,name,created_by) VALUES(7,'历史','合成图谱',1);
        INSERT INTO kg_nodes(id,graph_id,name,normalized) VALUES(8,7,'合成节点','合成节点');
        INSERT INTO anki_decks(id,title,subject,kg_graph_id,created_by) VALUES(3,'合成历史组','历史',7,1);
        INSERT INTO anki_cards(id,deck_id,front_html,back_html,normalized_front_hash,
                               normalized_front_text,kg_node_id) VALUES(9,3,'合成问题','合成答案','hash','合成问题',8);
        INSERT INTO student_anki_subscriptions(id,student_id,deck_id) VALUES(4,2,3);
        INSERT INTO student_anki_progress(id,student_id,card_id,deck_id,status,review_count,
                                          last_reviewed_at,next_review_at)
          VALUES(5,2,9,3,'mastered',6,'2026-12-08 09:00:00','2026-12-15 09:00:00');
        UPDATE sqlite_sequence SET seq=90 WHERE name='anki_cards';
    """)
    yield db
    db.close()


def _rows(db, table):
    return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]


def _objects(db):
    return [tuple(row) for row in db.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master "
        "WHERE type IN ('index','trigger','view') AND sql IS NOT NULL ORDER BY type,name"
    )]


def test_migration_preserves_rows_custom_schema_objects_and_sequence(legacy_db):
    db = legacy_db
    # Preserve additive metadata and user-defined schema objects, not just the
    # columns/indexes the current application knows about.
    db.executescript("""
        ALTER TABLE anki_cards ADD COLUMN custom_metadata TEXT NOT NULL DEFAULT 'keep';
        CREATE INDEX custom_anki_tags ON anki_cards(tags);
        CREATE VIEW custom_anki_view AS SELECT id,custom_metadata FROM anki_cards;
        CREATE TRIGGER custom_anki_update AFTER UPDATE OF tags ON anki_cards
          BEGIN UPDATE anki_cards SET custom_metadata=NEW.tags WHERE id=NEW.id; END;
    """)
    tables = ("anki_decks", "anki_cards", "student_anki_subscriptions", "student_anki_progress")
    before = {table: _rows(db, table) for table in tables}
    objects = _objects(db)
    database._migrate_anki_card_types(db)
    database._migrate_anki_card_types(db)
    assert {table: _rows(db, table) for table in tables} == before
    assert _objects(db) == objects
    assert db.execute("PRAGMA legacy_alter_table").fetchone()[0] == 0
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute("SELECT * FROM custom_anki_view").fetchone()["custom_metadata"] == "keep"
    assert db.execute("SELECT seq FROM sqlite_sequence WHERE name='anki_cards'").fetchone()[0] == 90

    for card_type in anki.CARD_TYPES:
        card_id = db.execute(
            "INSERT INTO anki_cards(deck_id,card_type,front_html,back_html,normalized_front_hash,"
            "normalized_front_text) VALUES(3,?,'合成正面','合成背面','hash','合成正面')", (card_type,)
        ).lastrowid
        assert card_id > 90
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE anki_cards SET card_type='unknown_type' WHERE id=9")

    db.execute("UPDATE anki_cards SET tags='custom-value' WHERE id=9")
    assert db.execute("SELECT custom_metadata FROM anki_cards WHERE id=9").fetchone()[0] == "custom-value"
    db.execute("DELETE FROM kg_nodes WHERE id=8")
    assert db.execute("SELECT kg_node_id FROM anki_cards WHERE id=9").fetchone()[0] is None
    db.execute("DELETE FROM anki_cards WHERE id=9")
    assert not _rows(db, "student_anki_progress")
    db.execute("DELETE FROM anki_decks WHERE id=3")
    assert not _rows(db, "anki_cards") and not _rows(db, "student_anki_subscriptions")


def test_migration_rolls_back_if_schema_object_restore_fails(legacy_db):
    db = legacy_db
    db.execute("CREATE TABLE migration_audit(id INTEGER)")
    db.execute("CREATE TRIGGER custom_restore AFTER UPDATE ON anki_cards "
               "BEGIN INSERT INTO migration_audit VALUES(NEW.id); END")
    before = _rows(db, "anki_cards")
    schema = db.execute("SELECT sql FROM sqlite_master WHERE name='anki_cards'").fetchone()[0]
    objects = _objects(db)

    # Reject a late DDL operation, after the old table was already replaced.
    def reject_trigger(action, arg1, arg2, db_name, source):
        if action == sqlite3.SQLITE_CREATE_TRIGGER and arg1 == "custom_restore":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    db.set_authorizer(reject_trigger)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            database._migrate_anki_card_types(db)
    finally:
        db.set_authorizer(None)
    assert _rows(db, "anki_cards") == before
    assert db.execute("SELECT sql FROM sqlite_master WHERE name='anki_cards'").fetchone()[0] == schema
    assert _objects(db) == objects
    assert db.execute("SELECT COUNT(*) FROM student_anki_progress").fetchone()[0] == 1
    assert db.execute("PRAGMA legacy_alter_table").fetchone()[0] == 0
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='anki_cards_type_migration'").fetchone() is None
    database._migrate_anki_card_types(db)


def test_migration_rejects_foreign_key_enabled_connection_without_losing_progress(legacy_db):
    db = legacy_db
    db.commit()
    db.execute("PRAGMA foreign_keys=ON")
    before = _rows(db, "student_anki_progress")
    with pytest.raises(RuntimeError, match="初始化连接"):
        database._migrate_anki_card_types(db)
    assert _rows(db, "student_anki_progress") == before
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_init_db_migrates_existing_database_idempotently(legacy_db, isolated_app):
    path = isolated_app.config["DB_PATH"]
    with sqlite3.connect(path) as target:
        legacy_db.backup(target)
    with isolated_app.app_context():
        database.init_db()
        database.init_db()
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT name FROM schema_migrations WHERE version=5").fetchone() == (
                "anki-card-type-check",)
        assert db.execute(
            "SELECT version,name FROM schema_migrations WHERE version BETWEEN 9 AND 11 "
            "ORDER BY version").fetchall() == [
                (9, "flashcard-library-additive-columns"),
                (10, "legacy-flashcard-scheduling-state"),
                (11, "legacy-flashcards-to-shared-decks"),
            ]
        assert db.execute("SELECT status,review_count FROM student_anki_progress WHERE id=5").fetchone() == ("mastered", 6)
        db.execute("UPDATE anki_cards SET card_type='methodology_template' WHERE id=9")
        db.execute("UPDATE anki_cards SET card_type='thematic_synthesis' WHERE id=9")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
