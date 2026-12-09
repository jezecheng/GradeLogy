"""学生错题状态、卡片流、组卷和迁移兼容测试。"""
import io
import json
import sqlite3

import pytest

import app as a
import db as db_module
from tests.test_system_bank import import_zip, package
from tests.test_student_bank import selection
from utilities import system_bank as bank


@pytest.fixture
def bank_app(teaching_app):
    return teaching_app


@pytest.fixture
def student_paper(bank_app):
    manifest = {
        "version": "1.0", "exam": {"title": "错题本阶段一试卷", "subject": "物理", "year": 2026,
                                    "exam_type": "模拟考试", "full_score": 10},
        "files": {}, "images": [], "questions": [
            {"key": "q0", "no": "1", "stem": "阶段一收录测试题", "answer": "答案"}],
    }
    result = import_zip(bank_app, package(manifest))
    with bank_app.app_context():
        db = a.get_db()
        rows = bank.paper_questions(db, result.paper_id)["rows"]
        return {"paper_id": result.paper_id, "question": rows[0], "version":
                bank.get_paper(db, result.paper_id)["content_hash"]}


def test_review_schema_migration_preserves_existing_data():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE student_question_reviews(id INTEGER PRIMARY KEY, student_id INTEGER, "
                "question_id INTEGER, status TEXT NOT NULL DEFAULT 'open', updated_at TEXT, "
                "UNIQUE(student_id,question_id))")
    con.execute("INSERT INTO student_question_reviews VALUES(1,3,40,'reviewed','2026-01-01')")
    db_module.migrate_student_reviews_schema(con)
    row = con.execute("SELECT student_id,question_id,status,dismissed,mastered_at "
                      "FROM student_question_reviews WHERE id=1").fetchone()
    assert row == (3, 40, "reviewed", 0, None)
    con.commit()
    con.close()


def test_exam_review_status_migration_preserves_rows_and_accepts_mastered():
    con = sqlite3.connect(":memory:")
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY);
        CREATE TABLE exams(id INTEGER PRIMARY KEY);
        CREATE TABLE exam_publications(id INTEGER PRIMARY KEY);
        INSERT INTO users VALUES(3);
        INSERT INTO exams VALUES(50);
        INSERT INTO exam_publications VALUES(60);
        CREATE TABLE student_exam_question_reviews(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
          publication_id INTEGER NOT NULL REFERENCES exam_publications(id) ON DELETE CASCADE,
          source_key TEXT NOT NULL, selected_parts TEXT NOT NULL DEFAULT '[]',
          status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','reviewed')),
          revision INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(student_id,exam_id,source_key));
        CREATE INDEX idx_student_exam_review ON student_exam_question_reviews(student_id,status);
        CREATE TRIGGER student_exam_review_exam_deleted AFTER DELETE ON exams
          BEGIN DELETE FROM student_exam_question_reviews WHERE exam_id=OLD.id; END;
        CREATE TRIGGER student_exam_review_publication_deleted AFTER DELETE ON exam_publications
          BEGIN DELETE FROM student_exam_question_reviews WHERE publication_id=OLD.id; END;
        CREATE TRIGGER student_exam_review_user_deleted AFTER DELETE ON users
          BEGIN DELETE FROM student_exam_question_reviews WHERE student_id=OLD.id; END;
        INSERT INTO student_exam_question_reviews(id,student_id,exam_id,publication_id,source_key,status)
          VALUES(7,3,50,60,'q0','reviewed');
    """)
    db_module._migrate_student_exam_review_status(con)
    con.execute("UPDATE student_exam_question_reviews SET status='mastered' WHERE id=7")
    assert con.execute("SELECT id,status FROM student_exam_question_reviews").fetchone() == (7, "mastered")
    assert con.execute("SELECT name FROM sqlite_master WHERE type='index' "
                        "AND name='idx_student_exam_review'").fetchone()
    con.execute("DELETE FROM exams WHERE id=50")
    assert con.execute("SELECT COUNT(*) FROM student_exam_question_reviews").fetchone()[0] == 0
    con.close()


def _status(client, source, record_id, status):
    return client.post("/student/wrong-questions/status", json={
        "source_type": source, "record_id": record_id, "status": status,
    }, headers={"X-CSRF-Token": "regression-token"})


def _answer(client, source, record_id, text="当时写下的答案"):
    return client.post("/student/wrong-questions/answer", json={
        "source_type": source, "record_id": record_id,
        "student_answer": text, "recall_status": "remembered",
        "figure_complexity": "unknown",
    }, headers={"X-CSRF-Token": "regression-token"})


def test_wrong_answer_note_required_before_learning(client_for):
    client = client_for(3)
    blocked = _status(client, "homework", 40, "reviewed")
    assert blocked.status_code == 400
    assert blocked.json["need_answer"] is True
    assert blocked.json["source_type"] == "homework" and blocked.json["record_id"] == 40
    empty = client.post("/student/wrong-questions/answer", json={
        "source_type": "homework", "record_id": 40,
        "student_answer": "", "recall_status": "remembered",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert empty.status_code == 400 and "记不清" in empty.json["error"]
    blank = client.post("/student/wrong-questions/answer", json={
        "source_type": "homework", "record_id": 40,
        "student_answer": "", "recall_status": "blank",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert blank.status_code == 200 and blank.json["ok"] is True
    assert _status(client, "homework", 40, "mastered").status_code == 200


def test_wrong_answer_note_photo_and_complex_geometry(client_for, teaching_app):
    client = client_for(3)
    image = (io.BytesIO(b"\x89PNG\r\n\x1a\nanswer-photo"), "answer.png")
    response = client.post(
        "/student/wrong-questions/answer",
        data={
            "_csrf": "regression-token", "source_type": "homework", "record_id": "40",
            "recall_status": "remembered", "student_answer": "F=ma",
            "error_reason": "漏看条件", "figure_complexity": "complex",
            "answer_image": image,
        },
        headers={"X-CSRF-Token": "regression-token", "Accept": "application/json"},
        content_type="multipart/form-data")
    assert response.status_code == 200, response.get_data(as_text=True)
    note = response.json["note"]
    assert note["figure_complexity"] == "complex" and note["answer_image_url"]
    page = client.get("/student/wrong-questions").get_data(as_text=True)
    assert "暂不支持自动生成复习卡片" in page and "data-has-answer=\"1\"" in page
    detail = client.get("/student/wrong-question/homework/40")
    assert detail.status_code == 200
    detail_html = detail.get_data(as_text=True)
    assert 'id="wq-answer-dialog"' in detail_html and "student_wrong_answer.js" in detail_html
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT student_answer,figure_complexity FROM student_wrong_question_notes "
                                 "WHERE student_id=3 AND source_type='homework' AND source_key='homework:40'").fetchone()
        assert tuple(row) == ("F=ma", "complex")


def test_wrong_answer_note_owner_isolation(client_for):
    response = client_for(4).post("/student/wrong-questions/answer", json={
        "source_type": "homework", "record_id": 40,
        "student_answer": "别人的答案", "recall_status": "remembered",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 404


def test_student_toggle_mastered_status_and_back(client_for, teaching_app):
    client = client_for(3)
    assert _answer(client, "homework", 40).status_code == 200
    response = _status(client, "homework", 40, "mastered")
    assert response.status_code == 200 and response.json["status"] == "mastered"
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT status,mastered_at FROM student_question_reviews "
                                 "WHERE student_id=3 AND question_id=40").fetchone()
        assert row["status"] == "mastered" and row["mastered_at"]
    response = _status(client, "homework", 40, "open")
    assert response.status_code == 200
    with teaching_app.app_context():
        row = a.get_db().execute("SELECT status,mastered_at FROM student_question_reviews "
                                 "WHERE student_id=3 AND question_id=40").fetchone()
        assert tuple(row) == ("open", None)
    form = client.post("/student/wrong-questions/status", data={
        "source_type": "homework", "record_id": "40", "status": "reviewed",
        "_csrf": "regression-token",
    })
    assert form.status_code == 302
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT status FROM student_question_reviews "
                                  "WHERE student_id=3 AND question_id=40").fetchone()[0] == "reviewed"


def test_dismiss_homework_hides_notebook_without_deleting_grading(client_for, teaching_app):
    client = client_for(3)
    response = client.post("/student/wrong-questions/dismiss", json={
        "items": [{"source_type": "homework", "id": 40}], "action": "dismiss",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200 and response.json["count"] == 1
    assert "合成作答" not in client.get("/student/wrong-questions").get_data(as_text=True)
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT verdict FROM questions WHERE id=40").fetchone()[0] == "错"
        assert db.execute("SELECT report_published FROM submissions WHERE id=30").fetchone()[0] == 1
        assert db.execute("SELECT dismissed FROM student_question_reviews "
                          "WHERE student_id=3 AND question_id=40").fetchone()[0] == 1
    restored = client.post("/student/wrong-questions/dismiss", json={
        "items": [{"source_type": "homework", "id": 40}], "action": "restore",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert restored.status_code == 200
    assert "合成作答" in client.get("/student/wrong-questions").get_data(as_text=True)


def test_dismiss_bank_review_physically_removes_student_entry(student_paper, client_for, route_url, bank_app):
    client = client_for(3)
    selection(client, route_url, student_paper, ["q0"])
    with bank_app.app_context():
        db = a.get_db()
        review_id = db.execute("SELECT id FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0]
        question_id = student_paper["question"]["id"]
    assert _answer(client, "bank", review_id).status_code == 200
    status_response = _status(client, "bank", review_id, "mastered")
    assert status_response.status_code == 200
    assert status_response.json["status"] == "mastered"
    assert _status(client_for(4), "bank", review_id, "open").status_code == 404
    response = client.post("/student/wrong-questions/dismiss", json={
        "items": [{"source_type": "bank", "id": review_id}],
    }, headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200
    with bank_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM student_bank_question_reviews WHERE id=?", (review_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM system_bank_questions WHERE id=?", (question_id,)).fetchone()[0] == 1
    restored = client.post("/student/wrong-questions/dismiss", json={
        "items": [{"source_type": "bank", "id": review_id}], "action": "restore",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert restored.status_code == 200 and restored.json["count"] == 1
    with bank_app.app_context():
        db = a.get_db()
        row = db.execute("SELECT status,question_id FROM student_bank_question_reviews WHERE id=?",
                         (review_id,)).fetchone()
        assert tuple(row) == ("mastered", question_id)
    request_data = {
        "items": [{"source_type": "bank", "id": review_id}],
    }
    removed_again = client.post("/student/wrong-questions/dismiss", json=request_data,
                                headers={"X-CSRF-Token": "regression-token"})
    assert removed_again.status_code == 200
    with bank_app.app_context():
        a.get_db().execute("UPDATE student_wrong_question_undo SET created_at=datetime('now','-10 seconds') "
                           "WHERE student_id=3 AND source_type='bank' AND original_id=?", (review_id,))
        a.get_db().commit()
    expired = client.post("/student/wrong-questions/dismiss", json={
        **request_data, "action": "restore",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert expired.status_code == 404


def test_batch_dismiss_and_mastered_and_cross_student_security(client_for, teaching_app):
    with teaching_app.app_context():
        a.get_db().execute("INSERT INTO questions(id,submission_id,no,ocr_text,verdict,reviewed,confidence) "
                           "VALUES(43,30,'2','第二道合成作答','半对',1,0.9)")
        a.get_db().commit()
    client = client_for(3)
    assert _answer(client, "homework", 40).status_code == 200
    assert _answer(client, "homework", 43).status_code == 200
    response = client.post("/student/wrong-questions/batch-status", json={
        "items": [{"source_type": "homework", "id": 40}, {"source_type": "homework", "id": 43}],
        "status": "mastered",
    }, headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200 and response.json["count"] == 2
    with teaching_app.app_context():
        assert a.get_db().execute("SELECT COUNT(*) FROM student_question_reviews "
                                  "WHERE student_id=3 AND status='mastered'").fetchone()[0] == 2
    response = client.post("/student/wrong-questions/dismiss", json={
        "items": [{"source_type": "homework", "id": 40}, {"source_type": "homework", "id": 43}],
    }, headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200 and response.json["count"] == 2
    forbidden = _status(client, "homework", 41, "mastered")
    assert forbidden.status_code == 404


def test_wrong_questions_page_renders_responsive_card_grid(client_for, teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO question_tags(lecture_id,question_key,question_no,tag,source) "
                   "VALUES(20,'q0','1','<script>alert(1)</script>','ai')")
        db.commit()
    html = client_for(3).get("/student/wrong-questions").get_data(as_text=True)
    assert 'class="wq-grid"' in html
    assert 'class="wq-card' in html and 'data-qid="40"' in html
    assert 'class="wq-btn-dismiss"' in html and 'class="wq-mastery-btn state-open"' in html
    assert 'class="wq-batch-compose"' in html
    assert 'class="wq-tag-chip"' in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<details class=\"card wq-course\"" not in html
    assert 'href="/static/student_wrong_questions.css"' in html
    assert 'src="/static/student_wrong_questions.js"' in html
    assert html.count('aria-label="按错题来源筛选"') == 1
    assert 'aria-label="错题来源"' not in html


def test_mastered_filter_uses_exact_three_state_status(client_for, teaching_app):
    client = client_for(3)
    assert _answer(client, "homework", 40).status_code == 200
    assert _status(client, "homework", 40, "mastered").status_code == 200
    mastered = client.get("/student/wrong-questions?review=mastered").get_data(as_text=True)
    learning = client.get("/student/wrong-questions?review=reviewed").get_data(as_text=True)
    assert 'data-qid="40"' in mastered
    assert 'data-qid="40"' not in learning


def test_unified_card_board_includes_only_students_own_bank_reviews(
        student_paper, client_for, route_url, bank_app):
    selection(client_for(3), route_url, student_paper, ["q0"])
    with bank_app.app_context():
        review_id = a.get_db().execute("SELECT id FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0]
    own = client_for(3).get("/student/wrong-questions").get_data(as_text=True)
    assert f'data-source-type="bank" data-status="open"' in own
    assert f'data-record-id="{review_id}"' in own
    assert "题库收录" in own and "阶段一收录测试题" in own
    assert "打开完整题库收录" in own
    bank_only = client_for(3).get("/student/wrong-questions?source=bank").get_data(as_text=True)
    assert 'data-source-type="bank"' in bank_only and 'data-source-type="homework"' not in bank_only
    assert 'data-source-type="bank"' not in client_for(4).get("/student/wrong-questions").get_data(as_text=True)


def test_paper_compose_empty_selection_guard(client_for):
    response = client_for(3).post("/student/paper-compose", data={
        "_csrf": "regression-token", "items": "[]",
    }, follow_redirects=True)
    assert response.status_code == 200
    assert "请至少选择 1 道错题" in response.get_data(as_text=True)


def test_paper_compose_preview_separates_answers_and_applies_layout(client_for, teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE questions SET standard_answer='PRIVATE_ANSWER_40' WHERE id=40")
        db.executemany(
            "INSERT INTO questions(id,submission_id,no,verdict,ocr_text,standard_answer,ai_comment) "
            "VALUES(?,30,?,'错',?,?,?)",
            [(43, "2", "作答二", "PRIVATE_ANSWER_43", "解析二"),
             (44, "3", "作答三", "PRIVATE_ANSWER_44", "解析三")],
        )
        db.commit()
    client = client_for(3)
    items = [{"source_type": "homework", "id": qid} for qid in (40, 43, 44)]
    options = client.post("/student/paper-compose", data={
        "_csrf": "regression-token", "items": json.dumps(items),
    })
    assert options.status_code == 200
    assert "试卷设置" in options.get_data(as_text=True)
    preview = client.post("/student/paper-compose/preview", data={
        "_csrf": "regression-token", "items": json.dumps(items),
        "title": "阶段三物理练习", "student_name": "测试学生", "student_class": "三年级",
        "columns": "2", "answer_pos": "end", "include_answers": "0", "answer_space": "1",
    })
    assert preview.status_code == 200
    html = preview.get_data(as_text=True)
    question_body, answer_sheet = html.split('<section class="paper-answer-sheet">', 1)
    assert html.count('<article class="paper-question">') == 3
    assert "paper-columns-2" in html and 'class="answer-space"' in html
    assert "阶段三物理练习" in html and "测试学生" in html and "三年级" in html
    assert "PRIVATE_ANSWER_40" not in question_body
    assert "PRIVATE_ANSWER_40" in answer_sheet and "解析三" in answer_sheet
    print_view = client.get("/student/wrong-questions/print?include_answers=0&answer_pos=end")
    assert print_view.status_code == 200
    assert "PRIVATE_ANSWER_40" not in print_view.get_data(as_text=True).split(
        '<section class="paper-answer-sheet">', 1)[0]


def test_paper_compose_accepts_mixed_visible_sources(
        student_paper, client_for, route_url, bank_app):
    client = client_for(3)
    selection(client, route_url, student_paper, ["q0"])
    with bank_app.app_context():
        bank_review_id = a.get_db().execute(
            "SELECT id FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0]
    items = [{"source_type": "homework", "id": 40},
             {"source_type": "bank", "id": bank_review_id}]
    response = client.post("/student/paper-compose", data={
        "_csrf": "regression-token", "items": json.dumps(items),
    })
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "已选 2 道题" in html and "阶段一收录测试题" in html
