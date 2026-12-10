"""Course exams are read-only materials supplied by the workbench, not grades."""
import json
from unittest import mock

from PIL import Image

import app as a
from utilities import exam_workspace, student_school_exams as school


def draft(application, *, with_questions=True):
    with application.app_context():
        db = a.get_db()
        course = exam_workspace.ensure_course(db, 2, "物理")
        Image.new("RGB", (60, 60), "white").save(application.config["STORAGE_DIR"] + "/draft.pdf", format="PDF")
        questions = [{"key": "q0", "no": "1", "source_no": "1", "stem": "工作台传输的合成题干",
                      "answer": "合成参考答案", "answer_source": "teacher_reference",
                      "solution": "先读题，再列式。", "method": "按条件建立关系",
                      "difficulty": 2, "difficulty_reason": "一步推理", "full_score": 2,
                      "tags": ["合成标签"], "method_tags": ["信息提取"],
                      "analysis_status": "done", "subquestions": []}]
        eid = db.execute("INSERT INTO exams(course_id,title,full_score,exam_pdf,scope_candidates,parse_status,workspace_stage) "
                         "VALUES(?,'传输试卷',2,'draft.pdf',?,'done',?)",
                         (course["id"], json.dumps(questions if with_questions else []),
                          "content_review" if with_questions else "structure_review")).lastrowid
        db.commit()
        return eid


def test_grade_report_and_direct_course_import_routes_are_not_registered(teaching_app, client_for):
    assert a.RETIRED_EXAM_ENDPOINTS.isdisjoint(teaching_app.view_functions)
    teacher = client_for(2)
    for path, method in (("/exam/50/scores", "POST"), ("/exam/50/scorecard/upload", "POST"),
                         ("/exam/50/scorecard/commit", "POST"), ("/exam/50/scorecard/check", "GET"),
                         ("/exam/50/student/3/grade", "POST"), ("/exam/50/report", "GET"),
                         ("/exam/50/report/view", "GET")):
        response = teacher.open(path, method=method, headers={"X-CSRF-Token": "regression-token"})
        assert response.status_code == 404


def test_course_processing_cannot_be_called_by_hidden_urls_or_internal_queue(teaching_app, client_for):
    teacher = client_for(2)
    with mock.patch.object(a, "_ai_task_queue") as queue:
        for path, method in (("/exam/50/upload", "POST"), ("/exam/50/scope/status", "GET"),
                             ("/exam/50/scope/edit", "POST"), ("/exam/50/scope/confirm", "POST"),
                             ("/exam/50/scope/regenerate", "POST")):
            response = teacher.open(path, method=method, headers={"X-CSRF-Token": "regression-token"})
            assert response.status_code == 410
        with teaching_app.test_request_context():
            result = a._queue_exam_analysis(50)
            assert result["queued"] is False and "工作台" in result["error"]
            assert a._exam_source_current(a.get_db(), {"id": 1}, 50, "", "") is False
        queue.submit.assert_not_called()


def test_legacy_grades_are_retained_but_not_shown_in_course_or_student_views(teaching_app, client_for, route_url):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO exam_scores(exam_id,student_id,score,comment,status,grading_report) "
                   "VALUES(50,3,'37.125','legacy-only-comment','recorded','legacy-only-report')")
        db.commit()
    teacher, student = client_for(2), client_for(3)
    for page in (teacher.get("/exam/50"), teacher.get(route_url("course_detail", cid=10)),
                 teacher.get(route_url("student_detail", cid=10, sid=3)), student.get("/student")):
        assert page.status_code == 200
        for private in ("37.125", "legacy-only-comment", "legacy-only-report"):
            assert private not in page.text
    detail = teacher.get("/exam/50").text
    assert "去工作台整理试卷" in detail
    assert 'id="scorecard-section"' not in detail and 'id="exam-score-entry"' not in detail
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT score FROM exam_scores WHERE exam_id=50 AND student_id=3").fetchone()[0] == "37.125"


def test_workbench_edit_and_transfer_still_allow_student_selection(teaching_app, client_for, route_url):
    eid = draft(teaching_app)
    teacher, student = client_for(2), client_for(3)
    assert teacher.get(f"/exam/{eid}").status_code == 200
    edited = teacher.post(f"/exam/{eid}/scope/edit", json={"question_key": "q0", "field": "difficulty", "value": 2},
                          headers={"X-CSRF-Token": "regression-token"})
    assert edited.status_code == 200
    approved = teacher.post(f"/exam-workspace/{eid}/approve-content",
                            headers={"X-CSRF-Token": "regression-token"})
    assert approved.status_code == 302
    transferred = teacher.post(f"/exam-workspace/{eid}/transfer", data={"course_id": 10},
                               headers={"X-CSRF-Token": "regression-token"})
    assert transferred.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        imported = db.execute("SELECT * FROM exams WHERE course_id=10 AND title='传输试卷'").fetchone()
        assert imported is not None
        pid, _ = school.ensure_self_publication(db, imported)
        db.commit()
        pub = school.get_publication(db, 3, pid)
    page = student.get(route_url("student_school_paper", pid=pid))
    assert page.status_code == 200 and "工作台传输的合成题干" in page.text
    selected = student.post(route_url("student_school_selection", pid=pid) + "?key=q0",
                            data={"part_key": "q0", "revision": 0, "version": pub["version"]},
                            headers={"X-CSRF-Token": "regression-token", "Accept": "application/json"})
    assert selected.status_code == 200 and selected.json["keys"] == ["q0"]
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM exam_scores WHERE exam_id=?", (imported["id"],)).fetchone()[0] == 0
        assert school.review_for(db, 3, school.question_view(pub, "q0"))["status"] == "open"


def test_transfer_requires_structured_questions(teaching_app, client_for):
    eid = draft(teaching_app, with_questions=False)
    with teaching_app.app_context():
        before = a.get_db().execute("SELECT COUNT(*) FROM exams WHERE course_id=10").fetchone()[0]
    assert client_for(2).post(f"/exam-workspace/{eid}/transfer", data={"course_id": 10},
                            headers={"X-CSRF-Token": "regression-token"}).status_code == 302
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM exams WHERE course_id=10").fetchone()[0] == before


def test_workbench_transfer_is_blocked_until_teacher_approves_content(teaching_app, client_for):
    eid = draft(teaching_app)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE exams SET workspace_stage='content_review' WHERE id=?", (eid,))
        db.commit()
        before = db.execute("SELECT COUNT(*) FROM exams WHERE course_id=10").fetchone()[0]
    response = client_for(2).post(f"/exam-workspace/{eid}/transfer", data={"course_id": 10},
                                  headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM exams WHERE course_id=10").fetchone()[0] == before
        assert db.execute("SELECT COUNT(*) FROM tags WHERE tag='合成标签'").fetchone()[0] == 0


def test_structure_confirmation_is_the_only_enrichment_enqueue_gate(teaching_app, client_for):
    eid = draft(teaching_app)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE exams SET workspace_stage='structure_review',parse_status='structure_review',"
                   "workspace_mode='split' WHERE id=?", (eid,))
        db.commit()
    client = client_for(2)
    page = client.get(f"/exam/{eid}")
    assert page.status_code == 200 and "确认解构并开始 AI 处理" in page.text
    assert "AI 生成/补全全部" not in page.text
    assert client.post(f"/exam-workspace/{eid}/generate", headers={
        "X-CSRF-Token": "regression-token"}).status_code == 404
    queued = {"id": 98765, "status": "queued"}
    with mock.patch.object(a, "_ai_endpoint", return_value=("https://offline.example/v1", "synthetic", "mock-model", "")), \
            mock.patch.object(teaching_app.extensions["ai_task_queue"], "submit", return_value=(queued, "")) as submit:
        response = client.post(f"/exam-workspace/{eid}/confirm-structure", headers={
            "X-CSRF-Token": "regression-token"})
    assert response.status_code == 302
    submit.assert_called_once()
    assert callable(submit.call_args.kwargs["runner"])
    with teaching_app.app_context():
        exam = a.get_db().execute("SELECT workspace_stage,parse_status,structure_confirmed_signature "
                                  "FROM exams WHERE id=?", (eid,)).fetchone()
        assert tuple(exam[:2]) == ("generating", "queued") and exam[2]


def test_course_metadata_edit_does_not_change_original_paper_score(teaching_app, client_for):
    response = client_for(2).post("/exam/50/edit", data={"title": "关联试卷改名", "full_score": "999"},
                                 headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 302
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT title,full_score FROM exams WHERE id=50").fetchone()
        assert row["title"] == "关联试卷改名" and row["full_score"] == 2
