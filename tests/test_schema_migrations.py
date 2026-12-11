"""Versioned SQLite migration registry tests using isolated in-memory databases."""

import sqlite3

import pytest

from utilities.schema_migrations import Migration, apply_pending


def test_registry_adopts_legacy_review_table_and_is_idempotent():
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE student_question_reviews (id INTEGER PRIMARY KEY, "
        "student_id INTEGER, question_id INTEGER, updated_at TEXT, "
        "UNIQUE(student_id,question_id))")
    db.execute(
        "INSERT INTO student_question_reviews VALUES(1,3,40,'2026-01-01')")

    assert apply_pending(db) == [1]
    row = db.execute(
        "SELECT student_id,question_id,updated_at,status,dismissed,mastered_at "
        "FROM student_question_reviews WHERE id=1").fetchone()
    assert row == (3, 40, "2026-01-01", "open", 0, None)
    assert apply_pending(db) == []
    assert db.execute("SELECT version,name FROM schema_migrations").fetchall() == [
        (1, "student-question-review-state")]
    db.close()


def test_failed_migration_rolls_back_ddl_and_does_not_record_version():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY)")

    def fail_after_ddl(connection):
        connection.execute("ALTER TABLE sample ADD COLUMN added TEXT DEFAULT ''")
        raise RuntimeError("synthetic migration failure")

    with pytest.raises(RuntimeError, match="synthetic migration failure"):
        apply_pending(db, (Migration(7, "synthetic-failure", fail_after_ddl),))
    columns = {row[1] for row in db.execute("PRAGMA table_info(sample)")}
    assert "added" not in columns
    assert db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 0
    db.close()


def test_recorded_version_cannot_be_reused_for_a_different_migration_name():
    db = sqlite3.connect(":memory:")
    migration = Migration(4, "stable-name", lambda _db: None)
    assert apply_pending(db, (migration,)) == [4]
    with pytest.raises(RuntimeError, match="名称不匹配"):
        apply_pending(db, (Migration(4, "different-name", lambda _db: None),))
    db.close()
