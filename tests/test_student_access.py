"""Current permission contract: teachers global, students strictly self-scoped."""
import pytest

import app as a


@pytest.fixture
def private_records(teaching_app, tmp_path):
    with teaching_app.app_context():
        db = a.get_db()
        db.executemany("UPDATE questions SET ocr_text=? WHERE id=?",
                       [("PRIVATE_ANSWER_A", 40), ("PRIVATE_ANSWER_B", 41), ("PRIVATE_ANSWER_C", 42)])
        db.executemany("UPDATE submissions SET report_md=? WHERE id=?",
                       [("PRIVATE_REPORT_A", 30), ("PRIVATE_REPORT_B", 31), ("PRIVATE_REPORT_C", 32)])
        db.execute("INSERT INTO exams(id,course_id,title) VALUES(51,11,'OTHER_COURSE_EXAM')")
        db.executemany("INSERT INTO exam_scores(exam_id,student_id,score,comment,status) VALUES(?,?,?,?,'recorded')",
                       [(50, 3, "1", "PRIVATE_SCORE_A"), (50, 4, "2", "PRIVATE_SCORE_B"),
                        (51, 5, "3", "PRIVATE_SCORE_C")])
        db.execute("UPDATE exams SET exam_pdf='private-exam.pdf' WHERE id=50")
        db.commit()
    for name in ("synthetic-a.png", "synthetic-b.png", "synthetic-other.png", "private-exam.pdf"):
        (tmp_path / "uploads" / name).write_bytes(b"synthetic private file")
    return teaching_app


def test_student_home_ignores_forged_identity_and_hides_all_legacy_scores(private_records, client_for):
    page = client_for(3).get("/student?student_id=4&course=11")
    assert page.status_code == 200
    assert "PRIVATE_SCORE_A" not in page.text
    assert "PRIVATE_SCORE_B" not in page.text
    assert "PRIVATE_SCORE_C" not in page.text
    assert "OTHER_COURSE_EXAM" not in page.text


def test_wrong_questions_and_reports_only_show_self(private_records, client_for, route_url):
    page = client_for(3).get("/student/wrong-questions?student_id=4")
    assert "PRIVATE_ANSWER_A" in page.text
    assert "PRIVATE_ANSWER_B" not in page.text
    assert "PRIVATE_ANSWER_C" not in page.text
    report = client_for(3).get(route_url("student_report", sid=30))
    assert report.status_code == 200
    assert "接下来可以做" in report.text
    assert 'href="/student/wrong-question/homework/40"' in report.text
    for sid in (31, 32):
        assert client_for(3).get(route_url("student_report", sid=sid)).status_code == 404
    assert client_for(3).get(route_url("student_lecture_page", hid=21)).status_code == 403


@pytest.mark.parametrize("question_id", [41, 42])
@pytest.mark.parametrize("endpoint", ["student_question_mastered", "student_question_correction_add"])
def test_student_cannot_change_another_students_question(private_records, client_for, route_url, question_id, endpoint):
    response = client_for(3).post(route_url(endpoint, qid=question_id), headers={
        "X-CSRF-Token": "regression-token", "X-Requested-With": "XMLHttpRequest",
    }, data={"student_id": "4", "content": "must not write"})
    assert response.status_code == 404
    with private_records.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM question_corrections WHERE student_id=3").fetchone()[0] == 0


def test_student_cannot_read_other_files_or_teacher_exam_material(private_records, client_for):
    assert client_for(3).get("/files/synthetic-a.png").status_code == 200
    for name in ("synthetic-b.png", "synthetic-other.png", "private-exam.pdf"):
        assert client_for(3).get(f"/files/{name}").status_code == 403
        assert client_for(3).get(f"/files/{name}?meta=1").status_code == 403
    assert client_for(6).get("/files/synthetic-a.png").status_code == 200
    assert client_for(6).get("/exam/50").status_code == 200


@pytest.mark.parametrize("path", [
    "/exam/50/scorecard/commit", "/exam/50/student/4/grade", "/exam/50/student/4/upload-answer",
    "/exam/50/scores",
])
def test_student_cannot_use_teacher_write_endpoints(private_records, client_for, path):
    response = client_for(3).post(path, headers={"X-CSRF-Token": "regression-token"}, json={
        "rows": [{"name": "合成学生乙", "student_no": "0004", "total_score": 0}],
    })
    assert response.status_code == 404
    with private_records.app_context():
        assert a.get_db().execute("SELECT score FROM exam_scores WHERE exam_id=50 AND student_id=4").fetchone()[0] == "2"


def test_removed_course_membership_hides_stale_owned_learning_records(private_records, client_for, route_url):
    with private_records.app_context():
        db = a.get_db()
        db.execute("DELETE FROM enrollments WHERE course_id=10 AND student_id=3")
        db.commit()
    assert client_for(3).get(route_url("student_lecture_page", hid=20)).status_code == 403
    assert client_for(3).get(route_url("student_report", sid=30)).status_code == 404
    page = client_for(3).get("/student/wrong-questions")
    assert "PRIVATE_ANSWER_A" not in page.text
    assert client_for(3).get("/student/question/40/corrections").status_code == 404
