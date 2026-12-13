"""Security regression for private practice feedback and official-record isolation."""

import json

import app as a
from utilities import student_practice_grader


STUDENT_ANSWER = "SYNTHETIC_PRIVATE_STUDENT_ANSWER_4E"
RAW_REQUEST = "SYNTHETIC_RAW_REQUEST_4E"
RAW_RESPONSE = "SYNTHETIC_RAW_RESPONSE_4E"


class DeferredQueue:
    """Capture a grading task for explicit offline execution in the test."""

    def __init__(self):
        self.jobs = []

    def submit(self, teacher_id, operation_type, *, model, runner, **kwargs):
        operation = a._start_ai_operation(
            teacher_id, operation_type, model, course_id=kwargs.get("course_id"),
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


def _snapshot(db, table, order_by):
    return tuple(tuple(row) for row in db.execute(
        f"SELECT * FROM {table} ORDER BY {order_by}").fetchall())


def _seed_official_records_and_variant(db):
    # Make the seeded homework/report data non-empty so regressions cannot pass
    # merely because the official records were absent.
    db.execute(
        "INSERT INTO student_question_reviews(student_id,question_id,status) "
        "VALUES(3,40,'reviewed')")
    db.execute(
        "INSERT INTO exam_scores(exam_id,student_id,score,comment,status) "
        "VALUES(50,3,'2','synthetic official score','published')")
    db.execute(
        "UPDATE submissions SET report_md=?,report_detail=?,report_published=1 "
        "WHERE id=30",
        ("SYNTHETIC PUBLISHED REPORT", "SYNTHETIC REPORT DETAIL"))
    db.execute(
        "INSERT INTO exam_publications "
        "(exam_id,teacher_id,md_content,html_content,content_hash,visibility) "
        "VALUES(50,2,?,?,?,?)",
        ("SYNTHETIC PUBLISHED EXAM", "<p>SYNTHETIC PUBLISHED EXAM</p>",
         "synthetic-publication-hash", "students"))
    variant_id = db.execute(
        "INSERT INTO student_variant_questions "
        "(student_id,source_type,source_record_id,subject,title,question_type,stem,answer,"
        "solution,saved_at) VALUES(3,'manual',904,'英语','专属合成练习题','short_answer',"
        "'合成练习题干','B. Paris','合成练习解析','saved')"
    ).lastrowid
    db.commit()
    official_tables = {
        "questions": _snapshot(db, "questions", "id"),
        "student_question_reviews": _snapshot(db, "student_question_reviews", "id"),
        "exam_scores": _snapshot(db, "exam_scores", "exam_id,student_id"),
        "submissions": _snapshot(db, "submissions", "id"),
        "exam_publications": _snapshot(db, "exam_publications", "id"),
        "student_manual_wrong_questions": _snapshot(
            db, "student_manual_wrong_questions", "id"),
        "student_wrong_question_notes": _snapshot(db, "student_wrong_question_notes", "id"),
        "student_manual_question_attempts": _snapshot(
            db, "student_manual_question_attempts", "id"),
        "student_wrong_question_undo": _snapshot(
            db, "student_wrong_question_undo", "student_id,source_type,original_id"),
    }
    return variant_id, official_tables


def test_private_attempt_completion_cannot_change_official_records_or_log_answers(
        teaching_app, client_for, monkeypatch, caplog):
    with teaching_app.app_context():
        db = a.get_db()
        variant_id, official_before = _seed_official_records_and_variant(db)

    queue = DeferredQueue()
    monkeypatch.setattr(a, "_ai_task_queue", queue)
    monkeypatch.setattr(
        a, "_student_manual_ai_teacher",
        lambda _db, _student_id, _course_id: (
            2, ("https://offline.invalid/v1", "synthetic-api-key", "hai-openai/gpt-6-luna"), ""))

    def fake_chat_completion(_url, _key, payload, **kwargs):
        # The provider boundary is mocked; no network or model API is used.
        assert payload["model"] == "hai-openai/gpt-6-luna"
        assert kwargs["log_events"] is False
        usage_hook = kwargs["usage_hook"]
        event_id = usage_hook({"attempt": 1, "status": "running", "model": payload["model"]})
        usage_hook({
            "attempt": 1,
            "status": "success",
            "model": payload["model"],
            "provider_request_id": "synthetic-request-id",
            "prompt_tokens": 7,
            "completion_tokens": 5,
            "total_tokens": 12,
            "finish_reason": "stop",
            "usage_event_id": event_id,
            # These resemble unsafe transport/debug metadata. The practice
            # grader's usage boundary must not forward them to operation logs.
            "usage": {"answer": STUDENT_ANSWER, "request": RAW_REQUEST},
            "request_body": f"{RAW_REQUEST} {STUDENT_ANSWER}",
            "response_body": RAW_RESPONSE,
            "debug": {"student_answer": STUDENT_ANSWER, "response": RAW_RESPONSE},
            "_debug_secrets": [STUDENT_ANSWER, RAW_REQUEST, RAW_RESPONSE],
        })
        result = {
            "verdict": "correct",
            "confidence": 0.98,
            "score": 100,
            "feedback": f"仅供练习的反馈：{STUDENT_ANSWER}",
            "matched_points": [STUDENT_ANSWER],
            "missed_points": [],
            "possible_error": "",
        }
        return {"content": json.dumps(result, ensure_ascii=False)}, "stop", ""

    monkeypatch.setattr(student_practice_grader.llm, "chat_completion", fake_chat_completion)
    submitted = client_for(3).post(
        f"/student/practice-questions/{variant_id}/attempts",
        json={"answer": STUDENT_ANSWER, "idempotency_key": "phase-4e-private-flow"},
        headers={"X-CSRF-Token": "regression-token"},
    )
    assert submitted.status_code == 202
    assert len(queue.jobs) == 1
    attempt_id = submitted.json["attempt"]["id"]
    submitted_summary = json.dumps(submitted.json, ensure_ascii=False)
    assert STUDENT_ANSWER not in submitted_summary
    assert RAW_REQUEST not in submitted_summary and RAW_RESPONSE not in submitted_summary

    # A second student cannot read the private attempt, before or after grading.
    denied_before = client_for(4).get(f"/student/practice-attempts/{attempt_id}")
    assert denied_before.status_code == 404
    assert denied_before.headers["Cache-Control"] == "private, no-store"

    DeferredQueue.run(queue.jobs[0], teaching_app)

    completed = client_for(3).get(f"/student/practice-attempts/{attempt_id}")
    assert completed.status_code == 200
    assert completed.headers["Cache-Control"] == "private, no-store"
    assert completed.json["attempt"]["status"] == "completed"
    assert completed.json["attempt"]["verdict"] == "correct"
    safe_summary = json.dumps(completed.json, ensure_ascii=False)
    assert STUDENT_ANSWER not in safe_summary
    assert RAW_REQUEST not in safe_summary and RAW_RESPONSE not in safe_summary
    assert "[redacted]" in safe_summary

    denied_after = client_for(4).get(f"/student/practice-attempts/{attempt_id}")
    assert denied_after.status_code == 404
    assert denied_after.headers["Cache-Control"] == "private, no-store"

    with teaching_app.app_context():
        db = a.get_db()
        for table, before in official_before.items():
            order_by = {
                "exam_scores": "exam_id,student_id",
                "student_wrong_question_undo": "student_id,source_type,original_id",
            }.get(table, "id")
            assert _snapshot(db, table, order_by) == before, table

        stored_answer = db.execute(
            "SELECT answer_text,status FROM student_variant_attempts WHERE id=?",
            (attempt_id,),
        ).fetchone()
        assert tuple(stored_answer) == (STUDENT_ANSWER, "completed")

        operation_id = queue.jobs[0][1]["id"]
        operation = db.execute(
            "SELECT * FROM ai_operations WHERE id=?", (operation_id,)
        ).fetchone()
        assert operation["operation_type"] == "student_practice_grade"
        assert operation["status"] == "success"
        assert json.loads(operation["result_json"]) == {
            "attempt_id": attempt_id, "verdict": "correct"}
        usage_rows = db.execute(
            "SELECT * FROM ai_usage_events WHERE operation_id=?", (operation_id,)
        ).fetchall()
        assert usage_rows
        safe_metadata = repr(tuple(operation)) + repr([tuple(row) for row in usage_rows])
        for raw_value in (STUDENT_ANSWER, RAW_REQUEST, RAW_RESPONSE):
            assert raw_value not in safe_metadata

    assert STUDENT_ANSWER not in caplog.text
    assert RAW_REQUEST not in caplog.text
    assert RAW_RESPONSE not in caplog.text
