"""Versioned schema tests for private student practice error events."""

import sqlite3

import pytest

from utilities.schema_migrations import MIGRATIONS, apply_pending


def _db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY);
        CREATE TABLE student_variant_questions(id INTEGER PRIMARY KEY);
        CREATE TABLE student_variant_attempts(id INTEGER PRIMARY KEY);
        INSERT INTO users VALUES(3);
        INSERT INTO student_variant_questions VALUES(70);
        INSERT INTO student_variant_attempts VALUES(80);
    """)
    return db


def test_error_event_migration_is_versioned_idempotent_and_private():
    db = _db()
    migration = next(item for item in MIGRATIONS if item.version == 25)

    assert apply_pending(db, (migration,)) == [25]
    columns = {row["name"] for row in db.execute(
        "PRAGMA table_info(student_practice_error_events)")}
    assert columns >= {
        "student_id", "attempt_id", "variant_id", "subject", "question_type",
        "concepts_json", "source_type", "source_record_id", "category",
        "candidate_text", "student_text", "status", "confirmed_at", "dismissed_at",
    }
    indexes = {row["name"] for row in db.execute(
        "PRAGMA index_list(student_practice_error_events)")}
    assert indexes >= {
        "idx_student_practice_error_owner_status_created",
        "idx_student_practice_error_owner_concept",
    }
    foreign_keys = db.execute(
        "PRAGMA foreign_key_list(student_practice_error_events)").fetchall()
    assert {(row["table"], row["on_delete"]) for row in foreign_keys} == {
        ("users", "CASCADE"),
        ("student_variant_attempts", "CASCADE"),
        ("student_variant_questions", "CASCADE"),
    }

    db.execute(
        "INSERT INTO student_practice_error_events"
        "(student_id,attempt_id,variant_id,category,candidate_text) "
        "VALUES(3,80,70,'unclassified','合成错因候选')")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO student_practice_error_events"
            "(student_id,attempt_id,variant_id) VALUES(3,80,70)")
    assert apply_pending(db, (migration,)) == []
    db.execute("DELETE FROM student_variant_attempts WHERE id=80")
    assert db.execute("SELECT COUNT(*) FROM student_practice_error_events").fetchone()[0] == 0
    db.close()
