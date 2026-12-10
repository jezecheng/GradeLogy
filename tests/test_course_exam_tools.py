"""Assistant/MCP expose linked papers, never retired exam results."""
import json

import pytest

import app as a
from utilities import assistant, tags


@pytest.mark.parametrize("surface", ["chat", "mcp"])
def test_score_tools_are_removed_from_all_surfaces(surface):
    teacher = {tool["name"] for tool in assistant.tools_for_role("teacher", surface=surface)}
    student = {tool["name"] for tool in assistant.tools_for_role("student", surface=surface)}
    assert "exam_scores" not in teacher and "my_exam_scores" not in student
    assert "list_exams" in teacher and "my_course_papers" in student
    assert "error" in json.loads(assistant._call_teacher_tool("exam_scores", {"course": "10", "exam": "50"}, 2))
    assert "error" in json.loads(assistant._call_student_tool("my_exam_scores", {}, 3))


def legacy_results(db):
    db.execute("INSERT INTO exam_scores(exam_id,student_id,score,comment,status) "
               "VALUES(50,3,'37.125','legacy-only-result','recorded')")
    db.execute("INSERT INTO exam_tag_results(exam_id,student_id,course_id,question_no,question_key,tag,verdict) "
               "VALUES(50,3,10,'1','q0','仅历史考试标签','错')")
    db.commit()


def test_teacher_paper_list_does_not_read_results(teaching_app):
    with teaching_app.app_context():
        legacy_results(a.get_db())
        result = assistant.list_exams(2, "10")
    assert result["exams"][0]["id"] == 50
    for field in ("score", "full_score", "recorded", "absent", "pending", "students"):
        assert field not in result["exams"][0]
    assert "37.125" not in json.dumps(result) and "legacy-only-result" not in json.dumps(result)


def test_student_paper_list_is_enrollment_scoped_and_result_free(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        legacy_results(db)
        db.execute("INSERT INTO exams(course_id,title) VALUES(11,'不应看到的试卷')")
        db.commit()
        result = assistant.my_course_papers(3)
    assert [paper["id"] for paper in result["papers"]] == [50]
    assert result["papers"][0]["url"] == "/student/bank/school?course=10"
    assert "37.125" not in json.dumps(result) and "legacy-only-result" not in json.dumps(result)


def test_legacy_exam_verdicts_do_not_enter_wrong_question_or_tag_totals(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        legacy_results(db)
        result = assistant.my_wrong_questions(3)
        assert result["summary"]["homework"] == 1
        assert "exam" not in result["summary"]
        assert all(question["source"] != "exam" for question in result["questions"])
        assert "仅历史考试标签" not in json.dumps(result, ensure_ascii=False)
        assert tags.exam_tag_attempts(db, 3, 10) == []
        assert db.execute("SELECT COUNT(*) FROM exam_tag_results WHERE exam_id=50").fetchone()[0] == 1
        assert "error" in assistant.my_wrong_questions(3, source="exam")


def test_exam_only_weakness_is_inactive_but_personal_notes_and_raw_data_are_preserved(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        legacy_results(db)
        db.execute("INSERT INTO student_weak_points(student_id,course_id,tag,node_name,source_submission_id,"
                   "wrong_count,total_count) VALUES(3,10,'仅历史考试标签','仅历史考试标签',0,1,1)")
        db.commit()
        assert a._weak_point_groups(db, 3) == {}
        assert a._student_overview_stats(db, 3, [])["weak"] == 0
        db.execute("UPDATE student_weak_points SET student_note='我自己写的备注' WHERE student_id=3")
        db.commit()
        groups = list(a._weak_point_groups(db, 3).values())
        assert len(groups) == 1 and groups[0]["note"] == "我自己写的备注"
        assert groups[0]["wrong_count"] == 0 and groups[0]["total_count"] == 0
        stored = db.execute("SELECT wrong_count,student_note FROM student_weak_points WHERE student_id=3").fetchone()
        assert stored["wrong_count"] == 1 and stored["student_note"] == "我自己写的备注"


def test_teacher_cannot_retrieve_retired_exam_grading_report_through_debug(teaching_app, client_for, route_url):
    with teaching_app.app_context():
        operation = a._start_ai_operation(2, "exam_grading", "test-model")
        a._finish_ai_operation(operation, "success", result={"report": "legacy-only-report"})
    page = client_for(2).get(route_url("teacher_ai_operation_debug", operation_id=operation["id"]))
    assert page.status_code == 404


def test_legacy_auto_emitted_manual_cards_are_inactive_and_preserved(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        legacy_id = db.execute("INSERT INTO student_manual_wrong_questions(student_id,course_id,subject,source_no,stem) "
                               "VALUES(3,10,'物理','exam:50:1','legacy-auto-card')").lastrowid
        own_id = db.execute("INSERT INTO student_manual_wrong_questions(student_id,course_id,subject,source_no,stem) "
                            "VALUES(3,10,'物理','个人练习1','personal-manual-card')").lastrowid
        db.commit()
        assert not a._student_wrong_item_exists(db, 3, {"source_type": "manual", "id": legacy_id})
        assert a._student_wrong_item_exists(db, 3, {"source_type": "manual", "id": own_id})
    student = client_for(3)
    page = student.get('/student/wrong-questions').text
    assert 'legacy-auto-card' not in page and 'personal-manual-card' in page
    assert student.get(f'/student/wrong-question/manual/{legacy_id}').status_code == 404
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT stem,dismissed FROM student_manual_wrong_questions WHERE id=?", (legacy_id,)).fetchone()
        assert tuple(row) == ('legacy-auto-card', 0)
