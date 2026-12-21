"""学生自主模拟考试：选卷、启动、作答、交卷、来源校验与越权隔离。"""
import json

import app as a

CSRF = {"X-CSRF-Token": "regression-token"}

MOTHER = {    "key": "q0", "no": "1", "stem": "母题条件一",
    "subquestions": [{"key": "q0.1", "no": "(1)", "stem": "小问一"},
                     {"key": "q0.2", "no": "(2)", "stem": "小问二"}],
}
MOTHER_TWO = {"key": "q1", "no": "2", "stem": "母题条件二"}


def seed_paper(app_, *, title="合成模拟卷", workflow_status="ready"):
    with app_.app_context():
        db = a.get_db()
        cur = db.execute(
            "INSERT INTO system_bank_papers(title,subject,year,exam_type,full_score,question_count,"
            "storage_key,package_name,package_sha256,content_hash,workflow_status,imported_by) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (title, "物理", 2026, "模拟考试", 100, 2, f"key-{title}", f"{title}.zip",
             f"sha-{title}", f"hash-{title}", workflow_status, 2))
        paper_id = cur.lastrowid
        for ordinal, question in enumerate((MOTHER, MOTHER_TWO), 1):
            db.execute(
                "INSERT INTO system_bank_questions"
                "(paper_id,source_key,ordinal,question_no,stem,answer,question_json) "
                "VALUES(?,?,?,?,?,?,?)",
                (paper_id, question["key"], ordinal, question["no"], question["stem"],
                 "参考答案", json.dumps(question, ensure_ascii=False)))
        db.commit()
        return paper_id


def seed_school_exam(app_):
    """把合成考试设为已推送，并挂一份学生可见的发布快照。"""
    with app_.app_context():
        db = a.get_db()
        db.execute("UPDATE exams SET pushed_at='2026-06-01 08:00:00', full_score=10 WHERE id=50")
        db.execute(
            "INSERT INTO exam_publications"
            "(exam_id,teacher_id,md_content,html_content,content_hash,visibility,include_answers,questions_json) "
            "VALUES(50,2,'','','school-hash','student',0,?)",
            (json.dumps([{"key": "sq0", "no": "1", "parts": [{"stem": "校内题一问"}]}],
                        ensure_ascii=False),))
        db.commit()


def start(client, route_url, paper_source, paper_id, time_limit=1800):
    return client.post(route_url("student_exam_start"), json={
        "paper_source": paper_source, "paper_id": paper_id,
        "time_limit_seconds": time_limit}, headers=CSRF)


def test_navigation_and_list_only_show_ready_papers(client_for, route_url, teaching_app):
    paper_id = seed_paper(teaching_app)
    seed_paper(teaching_app, title="未就绪合成卷", workflow_status="draft")

    client = client_for(3)
    home = client.get(route_url("student_home")).get_data(as_text=True)
    assert f'href="{route_url("student_exam_list")}"' in home

    html = client.get(route_url("student_exam_list")).get_data(as_text=True)
    assert "合成模拟卷" in html
    assert "未就绪合成卷" not in html
    assert route_url("student_exam_preview", paper_source="system_bank", paper_id=paper_id) in html


def test_start_creates_active_session_with_snapshots(client_for, route_url, teaching_app):
    paper_id = seed_paper(teaching_app)
    client = client_for(3)

    preview = client.get(route_url("student_exam_preview", paper_source="system_bank", paper_id=paper_id))
    assert preview.status_code == 200
    assert "母题条件一" in preview.get_data(as_text=True)

    data = start(client, route_url, "system_bank", paper_id, time_limit=1800).get_json()
    assert data["ok"] is True
    session_id = data["session_id"]
    assert data["redirect"] == route_url("student_exam_session", session_id=session_id)

    with teaching_app.app_context():
        db = a.get_db()
        session = db.execute("SELECT * FROM student_exam_sessions WHERE id=?", (session_id,)).fetchone()
        assert session["status"] == "active"
        assert session["time_limit_seconds"] == 1800
        assert session["total_questions"] == 2
        answers = db.execute(
            "SELECT * FROM student_exam_answers WHERE session_id=? ORDER BY question_index",
            (session_id,)).fetchall()
        assert [row["status"] for row in answers] == ["unanswered", "unanswered"]
        assert json.loads(answers[0]["snapshot_json"])["part_count"] == 3

    page = client.get(route_url("student_exam_session", session_id=session_id))
    assert page.status_code == 200
    assert "母题条件一" in page.get_data(as_text=True)


def test_start_rejects_bad_source_paper_and_time_limit(client_for, route_url, teaching_app):
    paper_id = seed_paper(teaching_app)
    client = client_for(3)

    assert start(client, route_url, "unknown", paper_id).status_code == 400
    assert start(client, route_url, "system_bank", 0).status_code == 400
    assert start(client, route_url, "system_bank", paper_id, time_limit=86400 * 8).status_code == 400
    assert start(client, route_url, "system_bank", 99999).status_code == 400


def test_answer_save_mark_submit_and_freeze(client_for, route_url, teaching_app):
    paper_id = seed_paper(teaching_app)
    client = client_for(3)
    session_id = start(client, route_url, "system_bank", paper_id).get_json()["session_id"]
    base = f"/student/exams/sessions/{session_id}/answers/1"

    saved = client.post(base + "/save", json={"answer_text": "$I=U/R$", "elapsed_seconds": 25},
                        headers=CSRF).get_json()
    assert saved["ok"] is True
    assert saved["answer"]["status"] == "answered"
    assert saved["answer"]["time_spent_seconds"] == 25
    assert saved["answer"]["answered_at"]

    marked = client.post(base + "/mark", json={"mark": "uncertain"}, headers=CSRF).get_json()
    assert marked["answer"]["status"] == "uncertain"
    cleared = client.post(base + "/mark", json={"mark": None}, headers=CSRF).get_json()
    assert cleared["answer"]["status"] == "answered"

    with teaching_app.app_context():
        db = a.get_db()
        used = db.execute("SELECT time_used_seconds FROM student_exam_sessions WHERE id=?",
                          (session_id,)).fetchone()["time_used_seconds"]
        assert used == 25

    submitted = client.post(f"/student/exams/sessions/{session_id}/submit",
                            json={"elapsed_seconds": 5}, headers=CSRF).get_json()
    assert submitted["ok"] is True
    with teaching_app.app_context():
        db = a.get_db()
        session = db.execute("SELECT * FROM student_exam_sessions WHERE id=?", (session_id,)).fetchone()
        assert session["status"] == "submitted"
        assert session["time_used_seconds"] == 30

    assert client.post(base + "/save", json={"answer_text": "改答案"}, headers=CSRF).status_code == 403


def test_session_isolation_and_abandon(client_for, route_url, teaching_app):
    paper_id = seed_paper(teaching_app)
    owner = client_for(3)
    session_id = start(owner, route_url, "system_bank", paper_id).get_json()["session_id"]

    outsider = client_for(4)
    assert outsider.get(route_url("student_exam_session", session_id=session_id)).status_code == 404
    assert outsider.post(
        f"/student/exams/sessions/{session_id}/answers/1/save",
        json={"answer_text": "冒名作答"}, headers=CSRF).status_code == 403
    assert owner.get(f"/student/exams/sessions/{session_id}/answers/1").get_json()["ok"] is True

    assert owner.post(f"/student/exams/sessions/{session_id}/abandon",
                      headers=CSRF).get_json()["ok"] is True
    with teaching_app.app_context():
        db = a.get_db()
        row = db.execute("SELECT status FROM student_exam_sessions WHERE id=?", (session_id,)).fetchone()
        assert row["status"] == "abandoned"
    result = owner.get(route_url("student_exam_session", session_id=session_id))
    assert "已放弃本次考试" in result.get_data(as_text=True)


def test_school_exam_requires_enrollment_and_publication(client_for, route_url, teaching_app):
    seed_school_exam(teaching_app)

    enrolled = client_for(3)
    listing = enrolled.get(route_url("student_exam_list")).get_data(as_text=True)
    assert "合成考试" in listing
    preview = enrolled.get(route_url("student_exam_preview", paper_source="school_exam", paper_id=50))
    assert preview.status_code == 200
    assert "校内题一问" in preview.get_data(as_text=True)

    data = start(enrolled, route_url, "school_exam", 50).get_json()
    assert data["ok"] is True
    with teaching_app.app_context():
        db = a.get_db()
        session = db.execute("SELECT * FROM student_exam_sessions WHERE id=?",
                             (data["session_id"],)).fetchone()
        assert session["paper_source"] == "school_exam"
        assert session["total_questions"] == 1
        assert session["paper_title"] == "合成考试"

    outsider = client_for(5)
    assert "合成考试" not in outsider.get(route_url("student_exam_list")).get_data(as_text=True)
    assert start(outsider, route_url, "school_exam", 50).status_code == 400
    assert outsider.get(
        route_url("student_exam_preview", paper_source="school_exam", paper_id=50)).status_code == 404
