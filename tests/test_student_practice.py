"""薄弱点针对性练习：页面脚本加载、汇总渲染、校内抽题与完成入库。"""
import json

import pytest

import app as a
from utilities import exam_export, practice_service as ps

TAG = "欧姆定律"
HEADERS = {"X-CSRF-Token": "regression-token"}
CANDIDATES = [
    {"key": "q0", "no": "1", "stem": "校内母题：电压为 U。", "answer": "PARENT_ANSWER",
     "subquestions": [
         {"key": "q0.1", "no": "(1)", "stem": "求电流。", "answer": "I=U/R",
          "solution": "按欧姆定律计算", "tags": [TAG]}]},
]


@pytest.fixture
def practice_paper(teaching_app):
    """发布一份学生可见的校内真题，同时留一份教师草稿用于排除验证。"""
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO exams(id,course_id,title) VALUES(52,10,'未发布草稿考试')")
        pid = exam_export.save_exam_publication(
            db, 50, 2, "练习用真题", "<p>练习用真题</p>",
            visibility="students", questions=CANDIDATES)
        exam_export.save_exam_publication(
            db, 52, 2, "老师草稿", "<p>老师草稿</p>",
            visibility="teacher", questions=CANDIDATES)
        db.commit()
    return pid


def _prepare(teaching_app, student_id=3, course_id=10):
    with teaching_app.app_context():
        return ps.prepare_session(
            a.get_db(), student_id, course_id, "t:" + TAG, TAG, [TAG], "物理")


def test_practice_session_page_loads_script(practice_paper, teaching_app, client_for, route_url):
    result = _prepare(teaching_app)
    html = client_for(3).get(
        route_url("session_page", sid=result["session_id"])).get_data(as_text=True)
    assert "student_practice.js" in html


def test_school_items_only_from_student_visible_publication(
        practice_paper, teaching_app, client_for, route_url):
    result = _prepare(teaching_app)
    assert result["sources"]["school"] == 1

    with teaching_app.app_context():
        db = a.get_db()
        items = db.execute(
            "SELECT * FROM student_practice_items WHERE session_id=?",
            (result["session_id"],)).fetchall()
    assert [it["source"] for it in items] == ["school"]
    snapshot = json.loads(items[0]["source_json"])
    assert snapshot["exam_id"] == 50
    assert snapshot["publication_id"] == practice_paper
    assert snapshot["source_key"] == "q0"
    assert "求电流" in snapshot["stem"]
    # 教师草稿（exam 52）不得进入练习包
    assert all("老师草稿" not in it["source_json"] for it in items)


def test_finish_writes_exam_review_and_summary_renders(
        practice_paper, teaching_app, client_for, route_url):
    sid = _prepare(teaching_app)["session_id"]
    client = client_for(3)

    saved = client.post(route_url("save_item", sid=sid, idx=1),
                        json={"my_answer": "I=0", "my_judge": "wrong"}, headers=HEADERS)
    assert saved.status_code == 200 and saved.json["ok"] is True

    finished = client.post(route_url("finish", sid=sid), json={}, headers=HEADERS)
    assert finished.status_code == 200 and finished.json["ok"] is True

    html = client.get(route_url("session_page", sid=sid, mode="summary")).get_data(as_text=True)
    assert "自测正确率" in html

    payload = client.get(route_url("summary_json", sid=sid))
    assert payload.status_code == 200
    assert payload.json["summary"]["self_rate"] == 0

    with teaching_app.app_context():
        db = a.get_db()
        exam_reviews = db.execute("""
            SELECT status FROM student_exam_question_reviews
            WHERE student_id=3 AND exam_id=50 AND source_key='q0'
        """).fetchall()
        bank_reviews = db.execute(
            "SELECT COUNT(*) FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0]
    assert [row["status"] for row in exam_reviews] == ["open"]
    # 校内真题不能写进题库错题本（id 空间不同）
    assert bank_reviews == 0
