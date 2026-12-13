"""Synthetic schema/store coverage for saved-variant practice attempts."""

import sqlite3

import pytest

import app as a
import db as db_module
from utilities import deletion
from utilities.schema_migrations import MIGRATIONS
from utilities.student_practice_attempts import (
    create_attempt, get_attempt, latest_attempt_summaries, mark_completed,
    mark_failed, mark_running, set_operation_id,
)
from utilities.student_practice_migrations import create_student_practice_attempts


def _database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY);
        CREATE TABLE student_variant_questions(
            id INTEGER PRIMARY KEY,student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            saved_at TEXT NOT NULL DEFAULT '');
        INSERT INTO users(id) VALUES(1),(2);
        INSERT INTO student_variant_questions(id,student_id,saved_at) VALUES
            (11,1,'2026-12-13'),(12,1,''),(21,2,'2026-12-13');
    """)
    create_student_practice_attempts(db)
    db.commit()
    return db


def test_migration_is_idempotent_and_defines_foreign_keys_and_indexes():
    db = _database()
    create_student_practice_attempts(db)
    columns = {row["name"] for row in db.execute(
        "PRAGMA table_info(student_variant_attempts)")}
    assert columns >= {
        "id", "student_id", "variant_id", "idempotency_key", "request_hash",
        "answer_text", "status", "verdict", "confidence", "score", "feedback_json",
        "error_code", "operation_id", "created_at", "started_at", "completed_at",
    }
    foreign_keys = db.execute("PRAGMA foreign_key_list(student_variant_attempts)").fetchall()
    assert {(row["table"], row["on_delete"]) for row in foreign_keys} == {
        ("users", "CASCADE"), ("student_variant_questions", "CASCADE")}
    indexes = {row["name"] for row in db.execute(
        "PRAGMA index_list(student_variant_attempts)")}
    assert indexes >= {
        "idx_student_variant_attempt_owner_variant_created",
        "idx_student_variant_attempt_owner_status_created",
    }
    owner_attempt = create_attempt(db, 1, 11, "cascade-owner", "owner answer")["attempt"]
    variant_attempt = create_attempt(db, 2, 21, "cascade-variant", "variant answer")["attempt"]
    db.execute("DELETE FROM student_variant_questions WHERE id=21")
    assert db.execute(
        "SELECT COUNT(*) FROM student_variant_attempts WHERE id=?",
        (variant_attempt["id"],)).fetchone()[0] == 0
    db.execute("DELETE FROM users WHERE id=1")
    assert db.execute(
        "SELECT COUNT(*) FROM student_variant_attempts WHERE id=?",
        (owner_attempt["id"],)).fetchone()[0] == 0
    assert next(m for m in MIGRATIONS if m.version == 24).name == (
        "student-variant-practice-attempts")
    db.close()


def test_registered_attempt_migration_applies_once():
    from utilities.schema_migrations import apply_pending

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY);
        CREATE TABLE student_variant_questions(
            id INTEGER PRIMARY KEY,student_id INTEGER NOT NULL REFERENCES users(id),
            saved_at TEXT NOT NULL DEFAULT '');
    """)
    migration = next(item for item in MIGRATIONS if item.version == 24)

    assert apply_pending(db, (migration,)) == [24]
    assert tuple(db.execute("SELECT version,name FROM schema_migrations").fetchone()) == (
        24, "student-variant-practice-attempts")
    assert apply_pending(db, (migration,)) == []
    db.close()


def test_create_requires_owned_saved_variant_and_valid_answer():
    db = _database()
    assert create_attempt(db, 1, 21, "owner", "answer")["outcome"] == "not_found"
    assert create_attempt(db, 1, 12, "unsaved", "answer")["outcome"] == "not_found"
    assert create_attempt(db, 1, 11, "empty", "  \n")["outcome"] == "invalid"
    assert create_attempt(db, 1, 11, "empty-key", "x" * 8001)["outcome"] == "invalid"
    assert create_attempt(db, 1, 11, "", "x")["outcome"] == "invalid"
    assert create_attempt(db, 1, 11, "k" * 81, "x")["outcome"] == "invalid"
    assert create_attempt(db, 1, 11, "valid", "  answer  ")["outcome"] == "created"
    db.close()


def test_idempotency_reuses_matching_request_and_rejects_changed_request():
    db = _database()
    first = create_attempt(db, 1, 11, "same-key", "answer")
    again = create_attempt(db, 1, 11, "same-key", "  answer ")
    changed = create_attempt(db, 1, 11, "same-key", "different")
    assert first["outcome"] == "created"
    assert again == {"outcome": "existing", "attempt": first["attempt"]}
    assert changed == {"outcome": "conflict", "attempt": None}
    db.close()


def test_rate_limits_and_summary_never_exposes_answer_or_secrets():
    db = _database()
    attempts = [create_attempt(db, 1, 11, f"key-{i}", f"private answer {i}")
                for i in range(5)]
    assert all(result["outcome"] == "created" for result in attempts)
    assert create_attempt(db, 1, 11, "sixth", "another")["outcome"] == "rate_limited"
    assert create_attempt(db, 1, 11, "key-0", "private answer 0")["outcome"] == "existing"
    summary = get_attempt(db, 1, attempts[0]["attempt"]["id"])
    assert summary == attempts[0]["attempt"]
    assert not ({"answer_text", "idempotency_key", "request_hash", "operation_id"}
                & set(summary))
    assert "private answer" not in repr(summary)
    db.close()


def test_status_transitions_latest_summaries_and_owner_scope():
    db = _database()
    created = create_attempt(db, 1, 11, "owner-1", "sensitive answer")["attempt"]
    other_owner = create_attempt(db, 2, 21, "owner-2", "other answer")["attempt"]
    attempt_id = created["id"]
    assert get_attempt(db, 2, attempt_id) is None
    assert set_operation_id(db, attempt_id, 345)
    assert mark_running(db, attempt_id)
    assert not mark_running(db, attempt_id)
    assert mark_completed(db, attempt_id, {
        "verdict": "partially_correct", "confidence": 0.75, "score": 80,
        "feedback": "合成反馈", "matched_points": ["sensitive answer"],
        "missed_points": [], "possible_error": "sensitive answer",
    })
    assert not mark_failed(db, attempt_id, "late_failure")
    completed = get_attempt(db, 1, attempt_id)
    assert completed["status"] == "completed"
    assert completed["feedback"] == {
        "feedback": "合成反馈", "matched_points": ["[redacted]"],
        "missed_points": [], "possible_error": "[redacted]",
    }
    assert "sensitive answer" not in repr(completed)
    assert set_operation_id(db, attempt_id, 999) is False

    failed_id = create_attempt(db, 1, 11, "owner-1-failed", "second answer")["attempt"]["id"]
    assert mark_running(db, failed_id)
    assert mark_failed(db, failed_id, "synthetic_error")
    assert get_attempt(db, 1, failed_id)["status"] == "failed"
    latest = latest_attempt_summaries(db, 1, [11, 21, 999])
    assert set(latest) == {11}
    assert latest[11]["id"] == failed_id
    assert latest_attempt_summaries(db, 2, [11, 21])[21]["id"] == other_owner["id"]
    assert latest_attempt_summaries(db, 1, []) == {}
    completed_before_operation_link = create_attempt(
        db, 1, 11, "completed-fast", "fast answer")["attempt"]["id"]
    assert mark_running(db, completed_before_operation_link)
    assert mark_completed(db, completed_before_operation_link, {
        "verdict": "correct", "confidence": 1.0, "score": 100,
        "feedback": "正确。", "matched_points": [], "missed_points": [],
        "possible_error": "",
    })
    # A fast worker can finish before the request thread attaches operation_id.
    assert set_operation_id(db, completed_before_operation_link, 456)
    assert not set_operation_id(db, completed_before_operation_link, 789)

    queued_failure = create_attempt(
        db, 1, 11, "queue-failure", "queued answer")["attempt"]["id"]
    assert mark_failed(db, queued_failure, "queue_unavailable")
    assert get_attempt(db, 1, queued_failure)["status"] == "failed"
    with pytest.raises(ValueError):
        mark_completed(db, failed_id, {"verdict": "unsupported"})
    db.close()


def test_daily_limit_caps_attempts_across_variants():
    db = _database()
    db.executemany(
        "INSERT INTO student_variant_questions(id,student_id,saved_at) VALUES(?,1,'saved')",
        [(100 + index,) for index in range(49)])
    for index in range(49):
        assert create_attempt(db, 1, 100 + index, f"daily-{index}", "answer")["outcome"] == "created"
    assert create_attempt(db, 1, 11, "daily-last", "answer")["outcome"] == "created"
    assert create_attempt(db, 1, 21, "not-owner", "answer")["outcome"] == "not_found"
    db.execute(
        "INSERT INTO student_variant_questions(id,student_id,saved_at) VALUES(999,1,'saved')")
    db.commit()
    assert create_attempt(db, 1, 999, "daily-over", "answer")["outcome"] == "rate_limited"
    db.close()


def test_restart_marks_inflight_attempt_failed_without_deleting_answer(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = db.execute(
            "INSERT INTO student_variant_questions"
            "(student_id,source_type,source_record_id,title,stem,answer,solution,saved_at) "
            "VALUES(3,'manual',900,'合成题','合成题干','合成答案','合成解析','saved')"
        ).lastrowid
        attempt = create_attempt(
            db, 3, variant_id, "restart-key", "private answer retained")["attempt"]
        operation_id = db.execute(
            "INSERT INTO ai_operations(teacher_id,operation_type,status,started_at,resource_key) "
            "VALUES(2,'student_practice_grade','running',CURRENT_TIMESTAMP,?)",
            (f"student-practice-attempt:{attempt['id']}",),
        ).lastrowid
        assert set_operation_id(db, attempt["id"], operation_id)
        assert mark_running(db, attempt["id"])
        db.commit()
        db_module.close_db()

        db_module.init_db(recover_interrupted=True)

        recovered = a.get_db().execute(
            "SELECT status,error_code,answer_text FROM student_variant_attempts WHERE id=?",
            (attempt["id"],),
        ).fetchone()
        operation = a.get_db().execute(
            "SELECT status FROM ai_operations WHERE id=?", (operation_id,),
        ).fetchone()
        assert tuple(recovered) == ("failed", "interrupted", "private answer retained")
        assert operation["status"] == "failed"


def test_deleting_student_removes_private_attempt_answers_and_variants(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = db.execute(
            "INSERT INTO student_variant_questions"
            "(student_id,source_type,source_record_id,title,stem,answer,solution,saved_at) "
            "VALUES(3,'manual',901,'删除测试题','题干','答案','解析','saved')"
        ).lastrowid
        attempt = create_attempt(
            db, 3, variant_id, "delete-user", "private answer to remove")["attempt"]
        deletion.delete_user(db, 3, 1)
        db.commit()

        assert db.execute(
            "SELECT COUNT(*) FROM student_variant_attempts WHERE id=?",
            (attempt["id"],),
        ).fetchone()[0] == 0
        assert db.execute(
            "SELECT COUNT(*) FROM student_variant_questions WHERE id=?",
            (variant_id,),
        ).fetchone()[0] == 0
