"""Versioned schema coverage for personal practice-error card lineage."""

import sqlite3

import app as a
from utilities import deletion
from utilities.schema_migrations import MIGRATIONS, apply_pending


def test_personal_card_lineage_migration_preserves_old_notes_and_snapshot_sources():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY);
        CREATE TABLE student_variant_questions(id INTEGER PRIMARY KEY);
        CREATE TABLE student_variant_attempts(id INTEGER PRIMARY KEY);
        CREATE TABLE student_practice_error_events(
            id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL REFERENCES users(id),
            attempt_id INTEGER NOT NULL REFERENCES student_variant_attempts(id),
            variant_id INTEGER NOT NULL REFERENCES student_variant_questions(id));
        CREATE TABLE flashcard_decks(id INTEGER PRIMARY KEY);
        CREATE TABLE flashcard_notes(
            id INTEGER PRIMARY KEY, deck_id INTEGER NOT NULL,
            front_html TEXT NOT NULL, back_html TEXT NOT NULL,
            tags TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'manual');
        INSERT INTO users VALUES(3);
        INSERT INTO student_variant_questions VALUES(7);
        INSERT INTO student_variant_attempts VALUES(11);
        INSERT INTO student_practice_error_events(id,student_id,attempt_id,variant_id)
            VALUES(19,3,11,7);
        INSERT INTO flashcard_decks VALUES(23);
        INSERT INTO flashcard_notes(id,deck_id,front_html,back_html,tags,source)
            VALUES(29,23,'旧正面','旧背面','旧标签','manual');
    """)
    migration = next(item for item in MIGRATIONS if item.version == 26)

    assert apply_pending(db, (migration,)) == [26]
    columns = {row["name"] for row in db.execute("PRAGMA table_info(flashcard_notes)")}
    assert columns >= {
        "category", "source_type", "source_id", "part_key", "source_hash",
        "source_snapshot_json",
    }
    old = db.execute(
        "SELECT front_html,back_html,tags,category,source_type,source_snapshot_json "
        "FROM flashcard_notes WHERE id=29").fetchone()
    assert tuple(old) == ("旧正面", "旧背面", "旧标签", "unclassified", "", "{}")

    request_id = db.execute(
        "INSERT INTO student_practice_card_suggestion_requests(student_id,error_event_id) "
        "VALUES(3,19)").lastrowid
    db.execute(
        "INSERT INTO student_practice_card_suggestion_stages"
        "(token_hash,student_id,session_id,error_event_id,input_hash,candidate_hash,"
        "created_at,expires_at) VALUES('token-hash',3,'session',19,'input','catalog',1,2)")
    db.execute(
        "INSERT INTO flashcard_notes"
        "(id,deck_id,front_html,back_html,source,category,source_type,source_id,"
        "part_key,source_hash,source_snapshot_json) "
        "VALUES(30,23,'新正面','新背面','manual','common_mistake','practice_error',"
        "19,'variant:7','stable-hash','{\"candidate\":\"已确认的私人错因\"}')")
    db.commit()
    db.execute("DELETE FROM student_practice_error_events WHERE id=19")
    assert db.execute(
        "SELECT COUNT(*) FROM student_practice_card_suggestion_requests WHERE id=?",
        (request_id,)).fetchone()[0] == 0
    assert db.execute(
        "SELECT COUNT(*) FROM student_practice_card_suggestion_stages WHERE error_event_id=19"
    ).fetchone()[0] == 0
    snapshot_note = db.execute(
        "SELECT source_type,source_id,source_snapshot_json FROM flashcard_notes WHERE id=30"
    ).fetchone()
    assert tuple(snapshot_note) == (
        "practice_error", 19, '{"candidate":"已确认的私人错因"}')
    db.close()


def test_deleting_student_removes_personal_lineage_cards_but_not_system_cards(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        personal_deck = db.execute(
            "INSERT INTO flashcard_decks(scope,owner_id,name,subject) "
            "VALUES('personal',3,'练习错因卡','英语')").lastrowid
        personal_note = db.execute(
            "INSERT INTO flashcard_notes"
            "(deck_id,front_html,back_html,source,category,source_type,source_id,"
            "part_key,source_hash,source_snapshot_json) "
            "VALUES(?, '错因正面','改进步骤','manual','common_mistake','practice_error',"
            "81,'variant:90','hash','{}')",
            (personal_deck,),
        ).lastrowid
        personal_card = db.execute(
            "INSERT INTO flashcards(note_id,deck_id,front_html,back_html,content_hash,uid) "
            "VALUES(?,?,?,?,?,?)",
            (personal_note, personal_deck, "错因正面", "改进步骤", "hash", "personal-uid"),
        ).lastrowid
        system_deck = db.execute(
            "INSERT INTO flashcard_decks(scope,owner_id,name,subject,status) "
            "VALUES('system',NULL,'共享系统卡','英语','published')").lastrowid
        system_note = db.execute(
            "INSERT INTO flashcard_notes(deck_id,front_html,back_html,source) "
            "VALUES(?, '系统正面','系统背面','system')", (system_deck,)
        ).lastrowid
        system_card = db.execute(
            "INSERT INTO flashcards(note_id,deck_id,front_html,back_html,content_hash,uid) "
            "VALUES(?,?,?,?,?,?)",
            (system_note, system_deck, "系统正面", "系统背面", "system-hash", "system-uid"),
        ).lastrowid
        db.execute(
            "INSERT INTO student_flashcard_states(student_id,card_id,state) "
            "VALUES(3,?,'new')", (personal_card,))
        db.execute(
            "INSERT INTO student_flashcard_states(student_id,card_id,state) "
            "VALUES(3,?,'review')", (system_card,))
        db.execute(
            "INSERT INTO student_deck_subscriptions(student_id,deck_id) VALUES(3,?)",
            (system_deck,),
        )
        db.commit()

        deletion.delete_user(db, 3, 1)
        db.commit()

        assert db.execute("SELECT 1 FROM users WHERE id=3").fetchone() is None
        assert db.execute("SELECT 1 FROM flashcard_decks WHERE id=?", (personal_deck,)).fetchone() is None
        assert db.execute("SELECT 1 FROM flashcard_notes WHERE id=?", (personal_note,)).fetchone() is None
        assert db.execute("SELECT 1 FROM flashcards WHERE id=?", (personal_card,)).fetchone() is None
        assert db.execute("SELECT 1 FROM flashcard_decks WHERE id=?", (system_deck,)).fetchone()
        assert db.execute("SELECT 1 FROM flashcards WHERE id=?", (system_card,)).fetchone()
        assert db.execute("SELECT COUNT(*) FROM student_flashcard_states WHERE student_id=3").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM student_deck_subscriptions WHERE student_id=3").fetchone()[0] == 0
