"""Pure and persistence tests for interval-based self-rated practice mastery."""

import json

import app as a
import student_variant_routes
from utilities import deletion
from utilities import student_practice_attempts as attempts
from utilities import student_practice_scheduler as scheduler
from utilities import student_wrong_question_variants as variants
from utilities.student_practice_migrations import create_student_practice_variant_scheduler


_DAY = 24 * 60 * 60


def test_successful_self_ratings_need_distinct_days_and_mature_interval_to_master():
    now = 1_800_000_000
    day = (now + 8 * 60 * 60) // _DAY
    mature = {
        **scheduler.initial_state("hash"),
        "state": "review", "step": 0, "interval_days": 21,
        "success_count": 2, "success_days": 1, "last_success_day": day,
        "reps": 4,
    }
    same_day = scheduler.transition(mature, "good", now, "hash")
    assert same_day["state"] == "review"
    assert same_day["success_count"] == 3
    assert same_day["success_days"] == 1

    next_day = scheduler.transition(same_day, "easy", now + _DAY, "hash")
    assert next_day["state"] == "mastered"
    assert next_day["success_days"] == 2
    assert next_day["mastered_at"] == now + _DAY
    assert next_day["due_at"] > now + _DAY
    disabled = scheduler.transition(
        same_day, "easy", now + _DAY, "hash", mastery_enabled=False)
    assert disabled["state"] == "review"


def test_again_reverses_mastery_and_content_change_resets_learning_evidence():
    now = 1_800_000_000
    mastered = {
        **scheduler.initial_state("old-hash"),
        "state": "mastered", "interval_days": 30, "success_count": 5,
        "success_days": 3, "last_success_day": (now + 8 * 3600) // _DAY,
        "mastered_at": now - _DAY, "reps": 6,
    }
    forgotten = scheduler.transition(mastered, "again", now, "old-hash")
    assert forgotten["state"] == "lapsed"
    assert forgotten["lapses"] == 1
    assert forgotten["success_count"] == forgotten["success_days"] == 0
    assert forgotten["mastered_at"] is None

    edited = scheduler.transition(mastered, "good", now + _DAY, "new-hash")
    assert edited["reset_for_content_change"] is True
    assert edited["state_before"] == "new"
    assert edited["state"] == "learning"
    assert edited["success_count"] == 1


def _saved_variant(db, student_id=3):
    return db.execute(
        "INSERT INTO student_variant_questions"
        "(student_id,source_type,source_record_id,subject,title,question_type,"
        "tested_concepts_json,stem,answer,solution,saved_at) "
        "VALUES(?,'manual',990,'数学','调度合成题','unknown',?,'原题干','答案','解析',"
        "CURRENT_TIMESTAMP)",
        (student_id, json.dumps(["比例"], ensure_ascii=False)),
    ).lastrowid


def test_review_persistence_is_owner_scoped_and_content_edits_reset_state(teaching_app):
    now = 1_800_000_000
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = _saved_variant(db)
        db.commit()

        first = scheduler.review_variant(db, 3, variant_id, "good", now)
        assert first["state"] == "learning"
        assert scheduler.review_variant(db, 4, variant_id, "easy", now) is None
        state = db.execute(
            "SELECT state,reps,success_count,content_hash FROM student_practice_variant_states "
            "WHERE student_id=3 AND variant_id=?", (variant_id,)
        ).fetchone()
        assert (state["state"], state["reps"], state["success_count"]) == ("learning", 1, 1)
        old_hash = state["content_hash"]

        db.execute("UPDATE student_variant_questions SET stem='编辑后的题干' WHERE id=?",
                   (variant_id,))
        db.commit()
        updated = scheduler.review_variant(db, 3, variant_id, "easy", now + _DAY)
        assert updated["reset_for_content_change"] is True
        assert updated["success_count"] == 1
        state = db.execute(
            "SELECT state,reps,success_count,content_hash FROM student_practice_variant_states "
            "WHERE student_id=3 AND variant_id=?", (variant_id,)
        ).fetchone()
        assert state["content_hash"] != old_hash
        assert state["reps"] == 1  # Content revision begins a fresh scheduling history.
        assert db.execute(
            "SELECT COUNT(*) FROM student_practice_variant_reviews "
            "WHERE student_id=3 AND variant_id=?", (variant_id,)
        ).fetchone()[0] == 2


def test_state_filters_fade_mastered_items_but_reintroduce_them_when_due(teaching_app):
    now = 1_800_000_000
    with teaching_app.app_context():
        db = a.get_db()
        active_id = _saved_variant(db)
        faded_id = _saved_variant(db)
        due_id = _saved_variant(db)
        for variant_id, due_at in ((faded_id, now + _DAY), (due_id, now - 1)):
            db.execute(
                "INSERT INTO student_practice_variant_states"
                "(student_id,variant_id,state,interval_days,due_at,content_hash) "
                "VALUES(3,?,'mastered',30,?,'test-hash')", (variant_id, due_at))
        db.commit()
        active = scheduler.state_counts(db, 3, now)
        assert active == {"total": 3, "active": 2, "faded": 1, "mastered": 2}


def test_mastered_filter_keeps_faded_items_and_active_queue_prioritizes_due(teaching_app):
    now = 1_800_000_000
    with teaching_app.app_context():
        db = a.get_db()
        new_id = _saved_variant(db)
        due_id = _saved_variant(db)
        faded_id = _saved_variant(db)
        db.execute(
            "INSERT INTO student_practice_variant_states"
            "(student_id,variant_id,state,due_at,content_hash) VALUES(3,?,'review',?,'due')",
            (due_id, now - 10),
        )
        db.execute(
            "INSERT INTO student_practice_variant_states"
            "(student_id,variant_id,state,interval_days,due_at,content_hash) "
            "VALUES(3,?,'mastered',30,?,'faded')", (faded_id, now + _DAY))
        db.commit()

        active = variants.list_saved_variant_page(db, 3, now=now)
        active_ids = [item["id"] for item in active["items"]]
        assert faded_id not in active_ids
        assert active_ids[0] == due_id
        assert new_id in active_ids

        mastered = variants.list_saved_variant_page(
            db, 3, mastery_status="mastered", now=now)
        assert [item["id"] for item in mastered["items"]] == [faded_id]
        all_items = variants.list_saved_variant_page(
            db, 3, mastery_status="all", now=now)
        assert {item["id"] for item in all_items["items"]} == {new_id, due_id, faded_id}


def test_due_item_is_promoted_into_first_page_under_high_new_card_load(teaching_app):
    now = 1_800_000_000
    with teaching_app.app_context():
        db = a.get_db()
        due_id = _saved_variant(db)
        for _ in range(25):
            _saved_variant(db)
        db.execute(
            "INSERT INTO student_practice_variant_states"
            "(student_id,variant_id,state,due_at,content_hash) VALUES(3,?,'review',?,'due')",
            (due_id, now - 5),
        )
        db.commit()
        page = variants.list_saved_variant_page(db, 3, page_size=20, now=now)
        page_ids = [item["id"] for item in page["items"]]
        assert page["total"] == 26
        assert len(page_ids) == 20
        assert page_ids[0] == due_id
        assert due_id in page_ids


def test_mastery_feature_flag_stops_fading_and_keeps_mastered_items_visible(
        teaching_app, client_for):
    now = 1_800_000_000
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = _saved_variant(db)
        db.execute(
            "INSERT INTO student_practice_variant_states"
            "(student_id,variant_id,state,interval_days,due_at,content_hash) "
            "VALUES(3,?,'mastered',30,?,'content-hash')", (variant_id, now + _DAY))
        db.commit()
    teaching_app.config["STUDENT_PRACTICE_MASTERY_ENABLED"] = False
    response = client_for(3).get("/student/practice-questions")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "调度合成题" in html
    assert ">0</b> 暂时淡出" in html
    assert "掌握淡出当前已暂停" in html


def test_scheduler_migration_is_idempotent_and_account_deletion_clears_history(teaching_app):
    import sqlite3

    migration_db = sqlite3.connect(":memory:")
    migration_db.executescript(
        "CREATE TABLE users(id INTEGER PRIMARY KEY);"
        "CREATE TABLE student_variant_questions(id INTEGER PRIMARY KEY);"
    )
    create_student_practice_variant_scheduler(migration_db)
    create_student_practice_variant_scheduler(migration_db)
    assert migration_db.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
        "AND name IN ('student_practice_variant_states','student_practice_variant_reviews')"
    ).fetchone()[0] == 2
    migration_db.close()

    with teaching_app.app_context():
        db = a.get_db()
        variant_id = _saved_variant(db)
        scheduler.review_variant(db, 3, variant_id, "good", 1_800_000_000)
        db.commit()
        deletion.delete_user(db, 3, 1)
        db.commit()
        assert db.execute(
            "SELECT COUNT(*) FROM student_practice_variant_states WHERE student_id=3"
        ).fetchone()[0] == 0
        assert db.execute(
            "SELECT COUNT(*) FROM student_practice_variant_reviews WHERE student_id=3"
        ).fetchone()[0] == 0


def test_ai_correct_verdict_does_not_schedule_until_student_self_rates(
        teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = _saved_variant(db)
        created = attempts.create_attempt(db, 3, variant_id, "scheduler-ai-separation", "学生作答")
        attempt_id = created["attempt"]["id"]
        assert attempts.mark_running(db, attempt_id)
        assert attempts.mark_completed(db, attempt_id, {
            "verdict": "correct", "confidence": 0.99, "score": 100,
            "feedback": "合成正确反馈", "matched_points": [], "missed_points": [],
            "possible_error": "",
        })
        db.commit()
        assert db.execute(
            "SELECT COUNT(*) FROM student_practice_variant_states WHERE student_id=3"
        ).fetchone()[0] == 0

    fixed_now = 1_800_000_000
    monkeypatch.setattr(student_variant_routes.time, "time", lambda: fixed_now)
    client = client_for(3)
    url = f"/student/practice-questions/{variant_id}/review"
    assert client.post(url, json={"rating": "correct"},
                       headers={"X-CSRF-Token": "regression-token"}).status_code == 400
    assert client.post(url, json={"rating": "good", "verdict": "correct"},
                       headers={"X-CSRF-Token": "regression-token"}).status_code == 400
    foreign = client_for(4).post(url, json={"rating": "good"},
                                 headers={"X-CSRF-Token": "regression-token"})
    assert foreign.status_code == 404
    rated = client.post(url, json={"rating": "good"},
                        headers={"X-CSRF-Token": "regression-token"})
    assert rated.status_code == 200
    assert rated.headers["Cache-Control"] == "private, no-store"
    assert rated.json["state"] == "learning"
    with teaching_app.app_context():
        db = a.get_db()
        state = db.execute(
            "SELECT state,reps FROM student_practice_variant_states "
            "WHERE student_id=3 AND variant_id=?", (variant_id,)
        ).fetchone()
        assert (state["state"], state["reps"]) == ("learning", 1)
