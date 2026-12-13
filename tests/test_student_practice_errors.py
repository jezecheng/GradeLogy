"""Service-only coverage for student review of practice error candidates."""

import json
import sqlite3

from utilities import student_practice_errors as errors


def _database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE student_variant_questions(
            id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL, source_type TEXT,
            source_record_id INTEGER, subject TEXT, question_type TEXT,
            tested_concepts_json TEXT, UNIQUE(id,student_id));
        CREATE TABLE student_variant_attempts(
            id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL, variant_id INTEGER NOT NULL,
            status TEXT, verdict TEXT, feedback_json TEXT, answer_text TEXT);
        CREATE TABLE student_practice_error_events(
            id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL, attempt_id INTEGER NOT NULL,
            variant_id INTEGER NOT NULL, subject TEXT, question_type TEXT, concepts_json TEXT,
            source_type TEXT, source_record_id INTEGER, category TEXT, candidate_text TEXT,
            student_text TEXT, status TEXT, created_at TEXT, updated_at TEXT,
            confirmed_at TEXT, dismissed_at TEXT, UNIQUE(student_id,attempt_id));
    """)
    db.executemany(
        "INSERT INTO student_variant_questions "
        "(id,student_id,source_type,source_record_id,subject,question_type,tested_concepts_json) "
        "VALUES(?,?,?,?,?,?,?)",
        [
            (11, 1, "school", 801, "数学", "algebra", '["函数", "方程"]'),
            (21, 2, "bank", 902, "英语", "reading", '["推断"]'),
        ],
    )
    db.commit()
    return db


def _attempt(db, attempt_id, student_id, variant_id, verdict, possible_error,
             answer="SYNTHETIC PRIVATE ANSWER"):
    db.execute(
        "INSERT INTO student_variant_attempts "
        "(id,student_id,variant_id,status,verdict,feedback_json,answer_text) "
        "VALUES(?,?,?,'completed',?,?,?)",
        (attempt_id, student_id, variant_id, verdict,
         json.dumps({"possible_error": possible_error}, ensure_ascii=False), answer),
    )
    db.commit()


def test_create_candidate_only_for_incorrect_attempts_and_is_idempotent():
    db = _database()
    _attempt(db, 101, 1, 11, "correct", "")
    _attempt(db, 102, 1, 11, "uncertain", "无法可靠判断")
    _attempt(db, 103, 1, 11, "incorrect", "疑似复用了 SYNTHETIC PRIVATE ANSWER")
    _attempt(db, 104, 1, 11, "partially_correct", "步骤推导有误")
    _attempt(db, 105, 1, 11, "incorrect", "")

    assert errors.create_candidate(db, 1, 101) is None
    assert errors.create_candidate(db, 1, 102) is None
    candidate = errors.create_candidate(db, 1, 103)
    repeated = errors.create_candidate(db, 1, 103)
    assert candidate == repeated
    assert candidate["status"] == "pending"
    assert candidate["category"] == "unclassified"
    assert candidate["subject"] == "数学"
    assert candidate["question_type"] == "algebra"
    assert candidate["concepts"] == ["函数", "方程"]
    assert (candidate["source_type"], candidate["source_record_id"]) == ("school", 801)
    assert "[已隐藏作答]" in candidate["candidate_text"]
    assert "SYNTHETIC PRIVATE ANSWER" not in candidate["candidate_text"]
    assert not ({"answer_text", "idempotency_key", "request_hash"} & set(candidate))
    assert db.execute(
        "SELECT COUNT(*) FROM student_practice_error_events WHERE attempt_id=103"
    ).fetchone()[0] == 1

    partial = errors.create_candidate(db, 1, 104)
    assert partial["status"] == "pending"
    no_ai_cause = errors.create_candidate(db, 1, 105)
    assert no_ai_cause["status"] == "pending"
    assert no_ai_cause["candidate_text"] == ""
    assert errors.review_event(
        db, 1, no_ai_cause["id"], "confirm", category="other") is None
    manually_reviewed = errors.review_event(
        db, 1, no_ai_cause["id"], "confirm", category="other",
        student_text="我没有识别题目的限制条件")
    assert manually_reviewed["status"] == "confirmed"
    db.close()


def test_confirm_can_be_edited_then_dismissed_but_not_revived():
    db = _database()
    _attempt(db, 201, 1, 11, "partially_correct", "计算过程漏了一步")
    candidate = errors.create_candidate(db, 1, 201)

    confirmed = errors.review_event(
        db, 1, candidate["id"], "confirm", category="calculation", student_text="忘记验算")
    assert confirmed["status"] == "confirmed"
    assert confirmed["category"] == "calculation"
    assert confirmed["student_text"] == "忘记验算"
    assert confirmed["confirmed_at"]

    edited = errors.review_event(
        db, 1, candidate["id"], "confirm", category="method", student_text="方法选择不当")
    assert edited["status"] == "confirmed"
    assert edited["category"] == "method"
    assert edited["student_text"] == "方法选择不当"

    dismissed = errors.review_event(db, 1, candidate["id"], "dismiss")
    assert dismissed["status"] == "dismissed"
    assert dismissed["dismissed_at"]
    assert errors.review_event(
        db, 1, candidate["id"], "confirm", category="other") is None
    assert errors.get_event(db, 1, candidate["id"])["status"] == "dismissed"
    db.close()


def test_owner_scope_filters_and_invalid_reviews_do_not_write():
    db = _database()
    _attempt(db, 301, 1, 11, "incorrect", "混淆了条件")
    own = errors.create_candidate(db, 1, 301)
    _attempt(db, 302, 2, 21, "incorrect", "忽略了上下文", answer="other answer")
    other = errors.create_candidate(db, 2, 302)

    before = errors.get_event(db, 1, own["id"])
    assert errors.get_event(db, 2, own["id"]) is None
    assert errors.review_event(db, 2, own["id"], "dismiss") is None
    assert errors.list_events(db, 1) == [before]
    assert errors.list_events(db, 1, status="confirmed") == []
    assert errors.list_events(db, 1, subject="英语") == []
    assert errors.list_events(db, 1, question_type="algebra") == [before]

    for category in ("unclassified", "not-a-category", ["method"], None):
        assert errors.review_event(
            db, 1, own["id"], "confirm", category=category) is None
    assert errors.review_event(
        db, 1, own["id"], "confirm", category="other", student_text="x" * 501) is None
    assert errors.review_event(db, 1, own["id"], "unknown") is None
    assert errors.get_event(db, 1, own["id"]) == before
    assert errors.get_event(db, 1, other["id"]) is None
    assert errors.list_events(db, 2)[0]["id"] == other["id"]
    assert tuple(db.execute(
        "SELECT status,category,student_text FROM student_practice_error_events WHERE id=?",
        (own["id"],),
    ).fetchone()) == ("pending", "unclassified", None)
    db.close()
