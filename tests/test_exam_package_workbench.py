# -*- coding: utf-8 -*-
"""考试包工作台：隐藏课程、DOCX 上传与解析、传输/发布链路回归。"""
import io
import json
import os
import zipfile
from unittest import mock

import app as a
from utilities import exam_analysis, exam_parse, exam_workspace


def make_docx(text):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
            'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>' + text +
            "</w:t></w:r></w:p></w:body></w:document>")
    return buf.getvalue()


def storage_dir(application):
    return application.config["STORAGE_DIR"]


def make_question():
    return {"key": "q0", "no": "1", "source_no": "1", "hint": "单选题",
            "stem": "草稿题干", "answer": "A", "solution": "按题目条件判断。",
            "method": "提取已知条件", "difficulty": 2, "difficulty_reason": "直接判断。",
            "full_score": 3, "tags": ["力学"], "method_tags": ["受力分析"], "subquestions": []}


def attach_pdf(application, eid, cid, content=b"%PDF-1.4\n%minimal test pdf\n"):
    rel = f"course_{cid}/exams/exam_{eid}/paper.pdf"
    abs_path = os.path.join(storage_dir(application), *rel.split("/"))
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    with open(abs_path, "wb") as fh:
        fh.write(content)
    with application.app_context():
        db = a.get_db()
        db.execute("UPDATE exams SET exam_pdf=? WHERE id=?", (rel, eid))
        db.commit()
    return rel


def create_workspace_exam(application, title="工作台草稿", questions=None, *, stage="structure_review"):
    with application.app_context():
        db = a.get_db()
        course = exam_workspace.ensure_course(db, 2, "物理")
        questions = questions or []
        eid = db.execute(
            "INSERT INTO exams(course_id,title,full_score,scope_candidates,scope_selected,workspace_stage) "
            "VALUES(?,?,?,?,?,?)",
            (course["id"], title, 100,
             json.dumps(questions, ensure_ascii=False),
             json.dumps([q["key"] for q in questions], ensure_ascii=False), stage)).lastrowid
        db.commit()
        return eid, course["id"]


class _NoopQueue:
    def submit(self, *args, **kwargs):
        return {"id": 987654, "metadata": {}}, None


def test_workspace_course_hidden_and_draft_listed(teaching_app, client_for):
    eid, cid = create_workspace_exam(teaching_app, "工作台合成草稿", [make_question()])
    with teaching_app.app_context():
        db = a.get_db()
        assert exam_workspace.ensure_course(db, 2, "物理")["id"] == cid
        row = db.execute("SELECT * FROM courses WHERE id=?", (cid,)).fetchone()
        assert row["workspace_owner_id"] == 2
        assert row["name"] == exam_workspace.WORKSPACE_PREFIX + "物理"

    client = client_for(2)
    page = client.get("/exam-workspace")
    assert page.status_code == 200
    assert "工作台合成草稿" in page.get_data(as_text=True)

    courses_html = client.get("/courses").get_data(as_text=True)
    assert (exam_workspace.WORKSPACE_PREFIX + "物理") not in courses_html


def test_workspace_create_and_upload_docx(teaching_app, client_for):
    client = client_for(2)
    resp = client.post("/exam-workspace/create", data={
        "_csrf": "regression-token", "title": "DOCX 合成试卷", "subject": "物理",
        "exam_date": "2026-05-01", "full_score": "100"})
    assert resp.status_code == 302

    with teaching_app.app_context():
        db = a.get_db()
        exam = db.execute("SELECT * FROM exams WHERE title='DOCX 合成试卷'").fetchone()
        assert exam is not None
        eid = exam["id"]
        owner = db.execute("SELECT workspace_owner_id FROM courses WHERE id=?",
                           (exam["course_id"],)).fetchone()[0]
        assert owner == 2

    with mock.patch.object(a, "_ai_endpoint",
                           return_value=("http://ai.test", "key", "model", None)), \
         mock.patch.object(a, "_ai_task_queue", _NoopQueue()):
        resp = client.post(f"/exam/{eid}/upload", data={
            "mode": "split", "_csrf": "regression-token",
            "exam_pdf": (io.BytesIO(make_docx("第一题")), "试卷.docx")},
            content_type="multipart/form-data")
    assert resp.status_code == 302

    with teaching_app.app_context():
        db = a.get_db()
        exam = db.execute("SELECT * FROM exams WHERE id=?", (eid,)).fetchone()
        assert exam["exam_pdf"] == "" and exam["answer_pdf"] == ""
        assert exam["parse_status"] == "queued"
        path = os.path.join(storage_dir(teaching_app), f"course_{exam['course_id']}",
                            "exams", f"exam_{eid}", "exam.docx")
        assert os.path.isfile(path)

    html = client.get(f"/exam/{eid}").get_data(as_text=True)
    assert "识别只生成题目结构，不会提前调用答案/标签生成" in html
    assert "AI 生成/补全全部" not in html
    assert "传输到课程" in html and "发布到系统题库" in html
    assert "试卷 DOCX（仅文字解析）" in html
    # 工作台模式隐藏成绩相关区块
    assert "批量导入小分表" not in html
    assert "成绩录入" not in html


def test_docx_scope_runner_stops_at_structure_review(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        eid, cid = create_workspace_exam(teaching_app, "DOCX 解析草稿")
        rel = f"course_{cid}/exams/exam_{eid}"
        abs_dir = os.path.join(storage_dir(teaching_app), *rel.split("/"))
        os.makedirs(abs_dir, exist_ok=True)
        for name, text in (("exam.docx", "试卷文字"), ("answer.docx", "答案文字")):
            with open(os.path.join(abs_dir, name), "wb") as fh:
                fh.write(make_docx(text))

        op = a._start_ai_operation(2, "exam_scope", "test-model",
                                   course_id=cid, resource_key=f"exam:{eid}", status="queued")
        db.execute("UPDATE ai_operations SET status='running' WHERE id=?", (op["id"],))
        db.commit()

        questions = [{"key": "q0", "no": "1", "source_no": "1",
                      "stem": "合成题干", "stem_confidence": 95, "subquestions": []}]
        with mock.patch.object(a.kg_text, "extract_pages",
                               side_effect=lambda path: [(1, "文字")]), \
             mock.patch.object(exam_parse, "exam_scope_parse_text",
                               return_value=(questions, "")), \
             mock.patch.object(exam_parse, "exam_answer_extract_text",
                               side_effect=AssertionError("answer extraction must wait for teacher confirmation")) as answer_extract, \
             mock.patch.object(a, "_exam_analyze_ready") as analyze:
            a._exam_docx_scope_runner(db, op, eid, "split", f"{rel}/exam.docx",
                                      f"{rel}/answer.docx",
                                      ai_endpoint=("http://ai.test", "key", "model"))

        row = db.execute("SELECT * FROM exams WHERE id=?", (eid,)).fetchone()
        assert row["parse_status"] == "structure_review"
        assert row["workspace_stage"] == "structure_review"
        saved = json.loads(row["scope_candidates"])
        assert saved[0].get("answer", "") == ""
        assert saved[0].get("ai_marks")
        assert json.loads(row["ai_marks"])
        assert "请谨慎对待" in (row["description"] or "")
        answer_extract.assert_not_called()
        analyze.assert_not_called()
        status = db.execute("SELECT status FROM ai_operations WHERE id=?",
                            (op["id"],)).fetchone()[0]
        assert status == "success"


def test_transfer_and_publish_keep_source_pdf(teaching_app, client_for):
    eid, cid = create_workspace_exam(teaching_app, "带PDF草稿", [make_question()], stage="ready")
    attach_pdf(teaching_app, eid, cid)

    client = client_for(2)
    resp = client.post(f"/exam-workspace/{eid}/transfer",
                       data={"_csrf": "regression-token", "course_id": "10"})
    assert resp.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        copied = db.execute(
            "SELECT * FROM exams WHERE course_id=10 AND title='带PDF草稿'").fetchone()
        assert copied and copied["exam_pdf"]
        assert os.path.isfile(os.path.join(storage_dir(teaching_app),
                                           *copied["exam_pdf"].split("/")))

    resp = client.post(f"/exam-workspace/{eid}/publish-bank", data={
        "_csrf": "regression-token", "subject": "物理", "year": "2026", "exam_type": "月考"})
    assert resp.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        paper = db.execute("SELECT * FROM system_bank_papers").fetchone()
        assert paper and paper["exam_pdf"]
        path = os.path.join(storage_dir(teaching_app), "system_bank",
                            paper["storage_key"], paper["exam_pdf"])
        assert os.path.isfile(path)


def test_workspace_transfer_and_publish(teaching_app, client_for):
    eid, cid = create_workspace_exam(teaching_app, "可分发草稿", [make_question()], stage="ready")
    attach_pdf(teaching_app, eid, cid)
    client = client_for(2)

    resp = client.post(f"/exam-workspace/{eid}/transfer",
                       data={"_csrf": "regression-token", "course_id": "10"})
    assert resp.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        copied = db.execute(
            "SELECT * FROM exams WHERE course_id=10 AND title='可分发草稿'").fetchone()
        assert copied is not None and copied["id"] != eid, resp.get_data(as_text=True)[:2000]
        draft = db.execute("SELECT pushed_at,pushed_kind FROM exams WHERE id=?", (eid,)).fetchone()
        assert draft["pushed_at"] and draft["pushed_kind"] == "transfer"

    resp = client.post(f"/exam-workspace/{eid}/publish-bank", data={
        "_csrf": "regression-token", "subject": "物理",
        "year": "2026", "exam_type": "月考"})
    assert resp.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM system_bank_papers").fetchone()[0] == 1
        draft = db.execute("SELECT pushed_kind FROM exams WHERE id=?", (eid,)).fetchone()
        assert draft["pushed_kind"] == "publish"

    # 已推送的草稿归入可折叠分组，但不再出现在未推送列表里。
    html = client.get("/exam-workspace").get_data(as_text=True)
    assert "已推送（1）" in html and 'data-fold="workspace-pushed"' in html


def test_push_requires_exam_pdf(teaching_app, client_for):
    eid, _cid = create_workspace_exam(teaching_app, "仅DOCX草稿", [make_question()])
    client = client_for(2)

    resp = client.post(f"/exam-workspace/{eid}/transfer",
                       data={"_csrf": "regression-token", "course_id": "10"})
    assert resp.status_code == 302
    resp = client.post(f"/exam-workspace/{eid}/publish-bank", data={
        "_csrf": "regression-token", "subject": "物理", "year": "2026", "exam_type": "月考"})
    assert resp.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute(
            "SELECT COUNT(*) FROM exams WHERE course_id=10 AND title='仅DOCX草稿'").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM system_bank_papers").fetchone()[0] == 0
        draft = db.execute("SELECT pushed_at FROM exams WHERE id=?", (eid,)).fetchone()
        assert not draft["pushed_at"]


def test_append_exam_ai_notice_is_idempotent(teaching_app):
    eid, _ = create_workspace_exam(teaching_app, "简介追加草稿")
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE exams SET description='教师手写简介' WHERE id=?", (eid,))
        db.commit()
        a._append_exam_ai_notice(db, eid, "http://ai.test", "model-x")
        a._append_exam_ai_notice(db, eid, "http://ai.test", "model-x")
        desc = db.execute("SELECT description FROM exams WHERE id=?", (eid,)).fetchone()[0]
    assert desc.startswith("教师手写简介")
    assert desc.count("请谨慎对待") == 1
    assert "第三方云服务商的model-x生成" in desc


def test_scope_marks_aggregate_to_mother_and_exam():
    questions = [{"key": "q1", "subquestions": [
        {"key": "q1.1", "ai_marks": [{"vendor": "openai", "model": "GPT-5"}]},
        {"key": "q1.2", "ai_marks": [{"vendor": "google", "model": "Gemini 3 Pro"}]},
    ]}]
    a._tag_scope_items(questions, "GPT-5")
    marks = a._aggregate_question_ai_marks(questions)
    vendors = {mark["vendor"] for mark in marks}
    assert {"openai", "google"} <= vendors
    assert {mark["vendor"] for mark in questions[0]["ai_marks"]} == vendors
    assert a.ai_marks.normalize(questions[0]["ai_marks"])


def test_subject_icons_distinguish_subjects():
    from utilities.subject_icons import icon_for
    assert icon_for("物理") != icon_for("数学")
    assert icon_for("初中物理") == icon_for("物理")
    assert icon_for("道德与法治") == icon_for("道法")
    assert icon_for("") == "📚"


def test_readiness_auto_answer_allows_missing_answer():
    question = {"stem": "题干", "stem_confidence": 95, "subquestions": []}
    assert exam_analysis.readiness(question, auto_answer=True)[0] is True
    assert exam_analysis.readiness(question, auto_answer=False)[0] is False


def test_scope_parse_text_returns_normalized_questions():
    reply = json.dumps({"questions": [{"source_no": "1", "stem": "合成题干",
                                       "stem_confidence": 95}]},
                       ensure_ascii=False)
    with mock.patch.object(exam_parse.llm, "chat",
                           return_value=(reply, "stop", None)):
        questions, error = exam_parse.exam_scope_parse_text(
            "第一段题干\n\n第二段题干", "http://ai.test", "key", "model")
    assert error == ""
    assert questions and questions[0]["stem"] == "合成题干"
    assert questions[0]["no"] == "1"


def test_exam_delete_clears_related_ai_operations(teaching_app, client_for):
    """删除考试包后，其关联的排队/历史 AI 任务不应留在队列中。"""
    eid, cid = create_workspace_exam(teaching_app, "待删除草稿", [make_question()])
    with teaching_app.app_context():
        db = a.get_db()
        scope_op = a._start_ai_operation(2, "exam_scope", "test-model", course_id=cid,
                                         resource_key=f"exam:{eid}", status="queued")
        db.execute("UPDATE ai_operations SET exam_id=? WHERE id=?", (eid, scope_op["id"]))
        a._start_ai_operation(2, "exam_grading", "test-model", course_id=cid,
                              resource_key=f"exam_grading:{eid}:5", status="failed")
        db.commit()

    resp = client_for(2).post(f"/exam/{eid}/delete", data={"_csrf": "regression-token"})
    assert resp.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM exams WHERE id=?", (eid,)).fetchone()[0] == 0
        remaining = db.execute(
            "SELECT COUNT(*) FROM ai_operations WHERE exam_id=? OR resource_key=? OR resource_key LIKE ?",
            (eid, f"exam:{eid}", f"exam_grading:{eid}:%")).fetchone()[0]
        assert remaining == 0
