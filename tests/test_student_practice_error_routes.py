"""Offline route coverage for owner-scoped student practice error review."""

import pytest

import app as a
import student_variant_routes
from utilities import student_practice_errors as errors


_ANSWER = "合成私有练习作答"


def _insert_variant(db, student_id=3):
    cursor = db.execute(
        "INSERT INTO student_variant_questions "
        "(student_id,source_type,source_record_id,subject,title,question_type,"
        "tested_concepts_json,stem,answer,solution,saved_at) "
        "VALUES(?,?,?,'英语','合成错误复核题','grammar','[\"时态\"]',?,?,?,"
        "CURRENT_TIMESTAMP)",
        (student_id, "manual", 800 + student_id, "合成题干", "正确答案", "合成解析"),
    )
    return cursor.lastrowid


class DeferredQueue:
    """Hold the route's grading runner; no worker or model is started."""

    def __init__(self):
        self.jobs = []

    def submit(self, teacher_id, operation_type, *, model, runner, **kwargs):
        operation = a._start_ai_operation(
            teacher_id, operation_type, model,
            course_id=kwargs.get("course_id"),
            resource_key=kwargs.get("resource_key", ""), status="queued")
        self.jobs.append((runner, operation))
        return operation, None

    @staticmethod
    def run(job, application):
        runner, operation = job
        with application.app_context():
            db = a.get_db()
            db.execute("UPDATE ai_operations SET status='running' WHERE id=?",
                       (operation["id"],))
            db.commit()
            runner(db, operation)


def _install_grader(monkeypatch, verdict, possible_error="可能忽略了题目条件"):
    queue = DeferredQueue()
    monkeypatch.setattr(a, "_ai_task_queue", queue)
    monkeypatch.setattr(
        a, "_student_manual_ai_teacher",
        lambda _db, _student_id, _course_id: (
            2, ("https://offline.invalid/v1", "synthetic-secret", "synthetic-model"), ""))
    grade = {
        "verdict": verdict,
        "confidence": 0.9,
        "score": 60 if verdict in ("incorrect", "partially_correct") else 100,
        "feedback": "合成批改反馈",
        "matched_points": [],
        "missed_points": [],
        "possible_error": possible_error,
    }
    monkeypatch.setattr(
        student_variant_routes.practice_grader, "grade_answer",
        lambda *_args, **_kwargs: (grade, ""))
    return queue


def _submit(client, variant_id, key="synthetic-attempt"):
    return client.post(
        f"/student/practice-questions/{variant_id}/attempts",
        json={"answer": _ANSWER, "idempotency_key": key},
        headers={"X-CSRF-Token": "regression-token"})


def _snapshot_official_records(db):
    return {
        "question_verdicts": [tuple(row) for row in db.execute(
            "SELECT id,verdict FROM questions ORDER BY id")],
        "exam_scores": [tuple(row) for row in db.execute(
            "SELECT exam_id,student_id,score,comment,status FROM exam_scores "
            "ORDER BY exam_id,student_id")],
        "manual_wrong_questions": [tuple(row) for row in db.execute(
            "SELECT id,student_id,course_id,subject,source_no,stem,answer,solution "
            "FROM student_manual_wrong_questions ORDER BY id")],
    }


@pytest.mark.parametrize(
    ("verdict", "expected_event"),
    [("incorrect", True), ("partially_correct", True),
     ("correct", False), ("uncertain", False)],
)
def test_grader_runner_creates_candidates_only_for_wrong_verdicts(
        teaching_app, client_for, monkeypatch, verdict, expected_event):
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = _insert_variant(db)
        db.execute(
            "INSERT INTO exam_scores(exam_id,student_id,score,comment,status) "
            "VALUES(50,3,'2','synthetic official score','completed')")
        db.commit()
        official_before = _snapshot_official_records(db)

    queue = _install_grader(monkeypatch, verdict)
    created = _submit(client_for(3), variant_id)
    assert created.status_code == 202
    attempt_id = created.json["attempt"]["id"]
    DeferredQueue.run(queue.jobs[0], teaching_app)

    status = client_for(3).get(f"/student/practice-attempts/{attempt_id}")
    assert status.status_code == 200
    assert status.headers["Cache-Control"] == "private, no-store"
    assert status.json["attempt"]["verdict"] == verdict
    event = status.json["attempt"]["error_event"]
    assert (event is not None) is expected_event
    with teaching_app.app_context():
        db = a.get_db()
        events = db.execute(
            "SELECT id,status,category FROM student_practice_error_events "
            "WHERE student_id=3 AND attempt_id=?", (attempt_id,)).fetchall()
        assert len(events) == int(expected_event)
        if expected_event:
            assert tuple(events[0][1:]) == ("pending", "unclassified")
        assert _snapshot_official_records(db) == official_before


def test_error_review_owner_csrf_validation_and_transitions(
        teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = _insert_variant(db)
        db.commit()
        official_before = _snapshot_official_records(db)
    queue = _install_grader(monkeypatch, "incorrect")
    created = _submit(client_for(3), variant_id)
    assert created.status_code == 202
    attempt_id = created.json["attempt"]["id"]
    DeferredQueue.run(queue.jobs[0], teaching_app)
    event = client_for(3).get(
        f"/student/practice-attempts/{attempt_id}").json["attempt"]["error_event"]
    event_id = event["id"]
    url = f"/student/practice-errors/{event_id}/review"

    foreign = client_for(4).post(
        url, json={"action": "confirm", "category": "method"},
        headers={"X-CSRF-Token": "regression-token"})
    no_csrf = client_for(3).post(
        url, json={"action": "confirm", "category": "method"})
    invalid_category = client_for(3).post(
        url, json={"action": "confirm", "category": "not-a-category"},
        headers={"X-CSRF-Token": "regression-token"})
    assert foreign.status_code == 404
    assert no_csrf.status_code == 401
    assert invalid_category.status_code == 400
    assert foreign.headers["Cache-Control"] == "private, no-store"
    assert invalid_category.headers["Cache-Control"] == "private, no-store"

    owner = client_for(3)
    confirmed = owner.post(
        url, json={"action": "confirm", "category": "calculation",
                   "student_text": "漏做验算"},
        headers={"X-CSRF-Token": "regression-token"})
    assert confirmed.status_code == 200
    assert confirmed.headers["Cache-Control"] == "private, no-store"
    assert confirmed.json["event"]["status"] == "confirmed"
    assert confirmed.json["event"]["category"] == "calculation"
    assert confirmed.json["event"]["student_text"] == "漏做验算"

    edited = owner.post(
        url, json={"action": "confirm", "category": "method"},
        headers={"X-CSRF-Token": "regression-token"})
    assert edited.status_code == 200
    assert edited.json["event"]["category"] == "method"
    dismissed = owner.post(
        url, json={"action": "dismiss"},
        headers={"X-CSRF-Token": "regression-token"})
    assert dismissed.status_code == 200
    assert dismissed.json["event"]["status"] == "dismissed"

    missing = owner.post(
        "/student/practice-errors/9999999/review",
        json={"action": "dismiss"}, headers={"X-CSRF-Token": "regression-token"})
    assert missing.status_code == 404
    with teaching_app.app_context():
        db = a.get_db()
        saved = errors.get_event(db, 3, event_id)
        assert saved["status"] == "dismissed"
        assert _snapshot_official_records(db) == official_before


def test_list_context_and_latest_attempt_include_owner_safe_error_events(
        teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = _insert_variant(db)
        db.commit()
    queue = _install_grader(monkeypatch, "partially_correct")
    created = _submit(client_for(3), variant_id)
    attempt_id = created.json["attempt"]["id"]
    DeferredQueue.run(queue.jobs[0], teaching_app)

    captured = {}

    def capture_template(_template, **context):
        captured.update(context)
        return "captured"

    monkeypatch.setattr(student_variant_routes, "render_template", capture_template)
    response = client_for(3).get("/student/practice-questions?subject=%E8%8B%B1%E8%AF%AD")
    assert response.status_code == 200
    assert captured["pending_error_events"][0]["attempt_id"] == attempt_id
    assert captured["questions"][0]["latest_attempt"]["error_event"]["status"] == "pending"
    assert {value for value, _label in captured["error_category_options"]} == set(
        errors.ERROR_CATEGORIES - {"unclassified"})
    assert captured["error_summary"]["pending_count"] == 1

    foreign = client_for(4).get(f"/student/practice-attempts/{attempt_id}")
    assert foreign.status_code == 404


def test_deterministic_error_candidate_requires_student_supplied_cause(
        teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = _insert_variant(db)
        db.commit()
    queue = _install_grader(monkeypatch, "incorrect", possible_error="")
    created = _submit(client_for(3), variant_id, key="manual-error-cause")
    assert created.status_code == 202
    DeferredQueue.run(queue.jobs[0], teaching_app)
    event = client_for(3).get(
        f"/student/practice-attempts/{created.json['attempt']['id']}").json[
            "attempt"]["error_event"]
    assert event["status"] == "pending" and event["candidate_text"] == ""

    url = f"/student/practice-errors/{event['id']}/review"
    missing_text = client_for(3).post(
        url, json={"action": "confirm", "category": "concept_gap"},
        headers={"X-CSRF-Token": "regression-token"})
    with_text = client_for(3).post(
        url, json={"action": "confirm", "category": "concept_gap",
                   "student_text": "需要先识别题目条件"},
        headers={"X-CSRF-Token": "regression-token"})
    assert missing_text.status_code == 400
    assert with_text.status_code == 200
    assert with_text.json["event"]["status"] == "confirmed"
    assert with_text.json["event"]["student_text"] == "需要先识别题目条件"
