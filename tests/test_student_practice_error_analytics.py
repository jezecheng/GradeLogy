"""Isolated synthetic SQLite coverage for practice-error aggregation."""

import json
import sqlite3

import pytest

from utilities.student_practice_error_analytics import summary


def _database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""
        CREATE TABLE student_practice_error_events (
            id INTEGER PRIMARY KEY,
            student_id INTEGER NOT NULL,
            attempt_id INTEGER,
            variant_id INTEGER,
            subject TEXT,
            question_type TEXT,
            concepts_json TEXT,
            source_type TEXT,
            source_record_id INTEGER,
            category TEXT,
            candidate_text TEXT,
            student_text TEXT,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    return db


def _event(db, student_id, *, subject="英语", question_type="grammar", concepts=None,
           category="tense", status="confirmed", days_ago=0, candidate="private candidate",
           answer="private student answer"):
    concepts_json = concepts if isinstance(concepts, str) else json.dumps(
        concepts if concepts is not None else [], ensure_ascii=False)
    db.execute(
        "INSERT INTO student_practice_error_events "
        "(student_id,attempt_id,variant_id,subject,question_type,concepts_json,source_type,"
        "source_record_id,category,candidate_text,student_text,status,created_at) "
        "VALUES(?,1,1,?,?,?,'manual',1,?,?,?,?,datetime('now',?))",
        (student_id, subject, question_type, concepts_json, category, candidate, answer,
         status, f"-{days_ago} days"),
    )


def test_owner_isolation_and_only_confirmed_events_are_aggregated():
    db = _database()
    for _ in range(3):
        _event(db, 1, concepts=["本人概念"])
    _event(db, 1, status="pending", concepts=["待确认概念"])
    _event(db, 1, status="dismissed", concepts=["已忽略概念"])
    for _ in range(4):
        _event(db, 2, concepts=["他人概念"])

    result = summary(db, 1)

    assert result["sample_count"] == 3
    assert result["pending_count"] == 1
    assert result["data_sufficient"] is True
    assert result["concept_counts"] == [{"label": "本人概念", "count": 3}]
    assert "他人概念" not in repr(result)
    assert "private candidate" not in repr(result)
    assert "private student answer" not in repr(result)


def test_subject_question_type_filters_and_window_apply_to_pending_and_confirmed():
    db = _database()
    for _ in range(3):
        _event(db, 1, subject="英语", question_type="grammar", concepts=["目标"])
    _event(db, 1, subject="英语", question_type="reading")
    _event(db, 1, subject="数学", question_type="grammar")
    _event(db, 1, status="pending", subject="英语", question_type="grammar")
    _event(db, 1, status="pending", subject="英语", question_type="grammar", days_ago=31)
    _event(db, 1, subject="英语", question_type="grammar", days_ago=31)

    result = summary(db, 1, subject="英语", question_type="grammar")

    assert result["sample_count"] == 3
    assert result["pending_count"] == 1
    assert result["subject_counts"] == [{"label": "英语", "count": 3}]
    assert result["question_type_counts"] == [{"label": "grammar", "count": 3}]


def test_below_minimum_suppresses_every_distribution_but_keeps_counts():
    db = _database()
    _event(db, 1, concepts=["不应返回"])
    _event(db, 1, status="pending")

    result = summary(db, 1)

    assert result == {
        "sample_count": 1,
        "minimum_samples": 3,
        "data_sufficient": False,
        "category_counts": [],
        "concept_counts": [],
        "question_type_counts": [],
        "subject_counts": [],
        "pending_count": 1,
        "window_days": 30,
    }
    assert "不应返回" not in repr(result)


def test_invalid_concepts_and_categories_are_handled_without_breaking_summary():
    db = _database()
    _event(db, 1, category="", concepts="not-json")
    _event(db, 1, category=None, concepts={"not": "a list"})
    _event(db, 1, category=sqlite3.Binary(b"dirty"), concepts=["有效概念", 5, None])

    result = summary(db, 1)

    assert result["category_counts"] == [{"label": "other", "count": 3}]
    assert result["concept_counts"] == [{"label": "有效概念", "count": 1}]


def test_distribution_order_is_stable_by_count_then_label():
    db = _database()
    _event(db, 1, category="乙", concepts=["乙概念"])
    _event(db, 1, category="甲", concepts=["甲概念"])
    _event(db, 1, category="丙", concepts=["丙概念"])
    _event(db, 1, category="乙", concepts=["乙概念"])

    result = summary(db, 1, minimum_samples=1)

    assert result["category_counts"] == [
        {"label": "乙", "count": 2}, {"label": "丙", "count": 1},
        {"label": "甲", "count": 1},
    ]
    assert result["concept_counts"] == [
        {"label": "乙概念", "count": 2}, {"label": "丙概念", "count": 1},
        {"label": "甲概念", "count": 1},
    ]


@pytest.mark.parametrize("window_days", [0, -1, 366, True, 1.5, "30"])
def test_rejects_invalid_window_days(window_days):
    with pytest.raises(ValueError):
        summary(_database(), 1, window_days=window_days)


@pytest.mark.parametrize("minimum_samples", [0, -1, True, 1.5, "3", None])
def test_rejects_invalid_minimum_samples(minimum_samples):
    with pytest.raises(ValueError):
        summary(_database(), 1, minimum_samples=minimum_samples)
