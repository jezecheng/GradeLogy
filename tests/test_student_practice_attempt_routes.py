"""Owner-scoped student practice attempts; queues and graders stay offline."""

import json

import app as a
from utilities import student_practice_attempts as attempt_store


ANSWER = "这是一段只应保存在练习作答中的合成答案"


def _insert_variant(db, student_id, title, *, answer="B"):
    cursor = db.execute(
        "INSERT INTO student_variant_questions "
        "(student_id,source_type,source_record_id,subject,title,question_type,stem,answer,"
        "solution,saved_at) VALUES(?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)",
        (student_id, "manual", 900 + student_id, "英语", title, "grammar",
         "合成选择题题干", answer, "合成解析"))
    return cursor.lastrowid


class DeferredQueue:
    """Capture jobs for explicit in-context execution, without starting workers."""

    def __init__(self, *, fail=False):
        self.jobs = []
        self.fail = fail

    def submit(self, teacher_id, operation_type, *, model, runner, **kwargs):
        if self.fail:
            return None, "internal queue detail must not reach the student"
        operation = a._start_ai_operation(
            teacher_id, operation_type, model, course_id=kwargs.get("course_id"),
            resource_key=kwargs.get("resource_key", ""), status="queued")
        self.jobs.append((runner, operation, kwargs))
        return operation, None

    @staticmethod
    def run(job, application):
        runner, operation, _kwargs = job
        with application.app_context():
            db = a.get_db()
            db.execute("UPDATE ai_operations SET status='running' WHERE id=?",
                        (operation["id"],))
            db.commit()
            runner(db, operation)


def _install_offline_dependencies(monkeypatch, queue, grader=None):
    monkeypatch.setattr(a, "_ai_task_queue", queue)
    monkeypatch.setattr(
        a, "_student_manual_ai_teacher",
        lambda _db, _student_id, _course_id: (
            2, ("https://offline.invalid/v1", "test-secret", "synthetic-model"), ""))
    if grader is not None:
        monkeypatch.setattr("student_variant_routes.practice_grader.grade_answer", grader)


def _post(client, variant_id, key="request-1", answer=ANSWER, **extra):
    payload = {"answer": answer, "idempotency_key": key, **extra}
    return client.post(
        f"/student/practice-questions/{variant_id}/attempts", json=payload,
        headers={"X-CSRF-Token": "regression-token"})


def test_attempt_post_idempotency_conflict_and_csrf(teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        variant_id = _insert_variant(a.get_db(), 3, "专属练习题")
        a.get_db().commit()
    queue = DeferredQueue()
    _install_offline_dependencies(monkeypatch, queue)
    client = client_for(3)

    first = _post(client, variant_id, student_id=4)
    assert first.status_code == 202
    assert first.headers["Cache-Control"] == "private, no-store"
    assert first.json["attempt"]["status"] == "queued"
    assert first.json["status_url"] == f"/student/practice-attempts/{first.json['attempt']['id']}"
    assert len(queue.jobs) == 1
    _runner, operation, kwargs = queue.jobs[0]
    resource_key = f"student-practice-attempt:{first.json['attempt']['id']}"
    assert operation["operation_type"] == "student_practice_grade"
    assert kwargs["resource_key"] == kwargs["dedup_key"] == resource_key

    existing = _post(client, variant_id, student_id=4)
    assert existing.status_code == 200
    assert existing.headers["Cache-Control"] == "private, no-store"
    assert existing.json["attempt"]["id"] == first.json["attempt"]["id"]
    assert len(queue.jobs) == 1
    conflict = _post(client, variant_id, answer="不同作答")
    invalid = _post(client, variant_id, key="empty", answer=" ")
    not_found = _post(client_for(4), variant_id)
    assert conflict.status_code == 409 and invalid.status_code == 400
    assert not_found.status_code == 404
    assert all(response.headers["Cache-Control"] == "private, no-store"
               for response in (conflict, invalid, not_found))

    no_csrf = client.post(
        f"/student/practice-questions/{variant_id}/attempts",
        json={"answer": ANSWER, "idempotency_key": "csrf-check"})
    assert no_csrf.status_code == 401


def test_missing_ai_configuration_does_not_create_attempt(teaching_app, client_for,
                                                          monkeypatch):
    with teaching_app.app_context():
        variant_id = _insert_variant(a.get_db(), 3, "专属练习题")
        a.get_db().commit()
    monkeypatch.setattr(
        a, "_student_manual_ai_teacher",
        lambda _db, _student_id, _course_id: (2, None, "AI 配置不可用"))

    response = _post(client_for(3), variant_id)

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.json["error"] == "练习批改暂时不可用，请稍后重试"
    with teaching_app.app_context():
        count = a.get_db().execute(
            "SELECT COUNT(*) FROM student_variant_attempts WHERE variant_id=?",
            (variant_id,)).fetchone()[0]
        assert count == 0


def test_attempt_runner_poll_owner_and_private_result(teaching_app, client_for, monkeypatch,
                                                      caplog):
    with teaching_app.app_context():
        db = a.get_db()
        variant_id = _insert_variant(db, 3, "专属练习题")
        db.commit()
        official_before = db.execute("SELECT verdict FROM questions WHERE id=40").fetchone()[0]
    queue = DeferredQueue()

    def fake_grade(question, answer, api_url, api_key, model, *, usage_hook=None):
        assert question["answer"] == "B"
        assert answer == ANSWER
        assert (api_url, api_key, model) == (
            "https://offline.invalid/v1", "test-secret", "synthetic-model")
        if usage_hook:
            usage_hook({"attempt": 1, "status": "success", "prompt_tokens": 3})
        return ({"verdict": "correct", "confidence": 0.98, "score": 100,
                 "feedback": "作答正确。", "matched_points": [],
                 "missed_points": [], "possible_error": ""}, "")

    _install_offline_dependencies(monkeypatch, queue, fake_grade)
    created = _post(client_for(3), variant_id)
    assert created.status_code == 202
    attempt_id = created.json["attempt"]["id"]

    other_owner = client_for(4).get(f"/student/practice-attempts/{attempt_id}")
    assert other_owner.status_code == 404
    assert other_owner.headers["Cache-Control"] == "private, no-store"
    DeferredQueue.run(queue.jobs[0], teaching_app)

    polled = client_for(3).get(f"/student/practice-attempts/{attempt_id}")
    assert polled.status_code == 200
    assert polled.headers["Cache-Control"] == "private, no-store"
    assert polled.json["attempt"]["status"] == "completed"
    assert polled.json["attempt"]["verdict"] == "correct"
    serialized = json.dumps(polled.json, ensure_ascii=False)
    assert ANSWER not in serialized
    assert "answer_text" not in serialized and "operation_id" not in serialized

    with teaching_app.app_context():
        db = a.get_db()
        operation = db.execute(
            "SELECT result_json,error FROM ai_operations WHERE id=?",
            (queue.jobs[0][1]["id"],)).fetchone()
        assert json.loads(operation["result_json"]) == {
            "attempt_id": attempt_id, "verdict": "correct"}
        assert ANSWER not in operation["result_json"]
        assert ANSWER not in operation["error"]
        stored_answer = db.execute(
            "SELECT answer_text FROM student_variant_attempts WHERE id=?", (attempt_id,)
        ).fetchone()[0]
        assert stored_answer == ANSWER
        assert db.execute("SELECT verdict FROM questions WHERE id=40").fetchone()[0] == official_before
        usage = db.execute(
            "SELECT debug_json FROM ai_usage_events WHERE operation_id=?",
            (queue.jobs[0][1]["id"],)).fetchall()
        assert all(ANSWER not in (row[0] or "") for row in usage)
    assert ANSWER not in caplog.text


def test_attempt_queue_failure_keeps_answer_and_marks_failed(teaching_app, client_for,
                                                              monkeypatch):
    with teaching_app.app_context():
        variant_id = _insert_variant(a.get_db(), 3, "专属练习题")
        a.get_db().commit()
    _install_offline_dependencies(monkeypatch, DeferredQueue(fail=True))

    response = _post(client_for(3), variant_id)
    assert response.status_code == 503
    assert response.json["error"] == "练习批改暂时不可用，请稍后重试"
    with teaching_app.app_context():
        row = a.get_db().execute(
            "SELECT status,error_code,answer_text FROM student_variant_attempts "
            "WHERE variant_id=?", (variant_id,)).fetchone()
        assert row["status"] == "failed"
        assert row["error_code"] == "queue_unavailable"
        assert row["answer_text"] == ANSWER


def test_practice_status_filters_use_latest_owner_attempt(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        titles = ("尚未开始", "正在批改", "已经完成", "需要核对", "批改失败")
        ids = [_insert_variant(db, 3, title) for title in titles]
        pending = attempt_store.create_attempt(db, 3, ids[1], "pending-key", "答案二")
        completed = attempt_store.create_attempt(db, 3, ids[2], "completed-key", "答案三")
        uncertain = attempt_store.create_attempt(db, 3, ids[3], "uncertain-key", "答案四")
        failed = attempt_store.create_attempt(db, 3, ids[4], "failed-key", "答案五")
        assert pending["outcome"] == completed["outcome"] == "created"
        assert uncertain["outcome"] == failed["outcome"] == "created"
        attempt_store.mark_running(db, completed["attempt"]["id"])
        attempt_store.mark_completed(db, completed["attempt"]["id"], {
            "verdict": "correct", "confidence": 1, "score": 100,
            "feedback": "完成", "matched_points": [], "missed_points": [],
            "possible_error": ""})
        attempt_store.mark_running(db, uncertain["attempt"]["id"])
        attempt_store.mark_completed(db, uncertain["attempt"]["id"], {
            "verdict": "uncertain", "confidence": 0, "score": None,
            "feedback": "待核对", "matched_points": [], "missed_points": [],
            "possible_error": ""})
        attempt_store.mark_failed(db, failed["attempt"]["id"], "grading_unavailable")
        # A newer queued attempt must supersede an earlier completed one.
        latest = attempt_store.create_attempt(db, 3, ids[2], "latest-key", "更新作答")
        assert latest["outcome"] == "created"
        db.commit()

    client = client_for(3)
    expected = {
        "not_started": "尚未开始", "pending": "正在批改",
        "completed": None, "uncertain": "需要核对", "failed": "批改失败",
    }
    for status, title in expected.items():
        response = client.get(f"/student/practice-questions?practice_status={status}")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        if title:
            assert title in html
        else:
            assert "已经完成" not in html
        assert "尚未开始" not in html if status != "not_started" else True
    invalid = client.get("/student/practice-questions?practice_status=unknown")
    assert invalid.status_code == 400
