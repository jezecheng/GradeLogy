# -*- coding: utf-8 -*-
"""考试包草稿 HTTP 接口：外部读写与平台异步补全。"""
import base64
import json
import os
from unittest import mock

import pytest

import app as a
from utilities import assistant, exam_workspace

TOKEN = "draft-api-token"
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
    "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _storage_dir(application):
    return application.config["GRADELOGY_SETTINGS"]["STORAGE_DIR"]


def _attach_stem_image(application, eid, name="stem_fixture.png"):
    """给母题挂一张真实图片文件，模拟工作台里已有附图的草稿。"""
    with application.app_context():
        db = a.get_db()
        row = db.execute("SELECT course_id, scope_candidates FROM exams WHERE id=?",
                         (eid,)).fetchone()
        questions = json.loads(row["scope_candidates"])
        relative = f"course_{row['course_id']}/exams/exam_{eid}/{name}"
        questions[0]["stem_image"] = relative
        db.execute("UPDATE exams SET scope_candidates=? WHERE id=?",
                   (json.dumps(questions, ensure_ascii=False), eid))
        db.commit()
    path = os.path.join(_storage_dir(application), *relative.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as output:
        output.write(PNG_1PX)
    return relative


def _headers(token=TOKEN):
    return {"Authorization": f"Bearer {token}"}


def _workspace_exam(application, teacher_id=2, title="接口草稿", questions=None):
    questions = questions if questions is not None else [
        {"key": "q0", "no": "1", "stem": "题干", "answer": "",
         "subquestions": [{"key": "q0.1", "no": "(1)", "stem": "小问", "answer": ""}]}]
    with application.app_context():
        db = a.get_db()
        course = exam_workspace.ensure_course(db, teacher_id, "物理")
        eid = db.execute(
            "INSERT INTO exams(course_id,title,full_score,scope_candidates,scope_selected) "
            "VALUES(?,?,?,?,?)",
            (course["id"], title, 100, json.dumps(questions, ensure_ascii=False),
             json.dumps([q["key"] for q in questions], ensure_ascii=False))).lastrowid
        db.commit()
    return eid


@pytest.fixture
def api_app(teaching_app, monkeypatch):
    monkeypatch.setenv("GRADELOGY_USER", "reg_teacher")
    monkeypatch.setenv("GRADELOGY_API_TOKEN", TOKEN)
    monkeypatch.delenv("MCP_USER", raising=False)
    monkeypatch.delenv("MCP_BEARER_TOKEN", raising=False)
    with mock.patch.object(assistant, "DB_PATH", teaching_app.config["DB_PATH"]):
        yield teaching_app


def test_requires_valid_token(api_app):
    client = api_app.test_client()
    assert client.get("/api/exam-drafts").status_code == 401
    assert client.get("/api/exam-drafts", headers=_headers("wrong")).status_code == 401


def test_list_read_and_writeback(api_app):
    eid = _workspace_exam(api_app)
    client = api_app.test_client()

    listed = client.get("/api/exam-drafts", headers=_headers()).get_json()
    assert [draft["id"] for draft in listed["drafts"]] == [eid]

    draft = client.get(f"/api/exam-drafts/{eid}", headers=_headers()).get_json()
    assert draft["questions"][0]["key"] == "q0"
    assert draft["questions"][0]["subquestions"][0]["key"] == "q0.1"

    resp = client.post(f"/api/exam-drafts/{eid}/updates", headers=_headers(),
                       json={"updates": [{"key": "q0.1", "answer": "20 m/s",
                                          "tags": ["运动学"]}],
                             "ai_marks": [{"vendor": "openai", "model": "GPT-5"}]})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["updated_question_count"] == 1
    assert body["ai_marks"][0]["model"] == "GPT-5"

    draft = client.get(f"/api/exam-drafts/{eid}", headers=_headers()).get_json()
    child = draft["questions"][0]["subquestions"][0]
    assert child["answer"] == "20 m/s"
    assert child["tags"] == ["运动学"]


def test_writeback_rejects_unknown_key(api_app):
    eid = _workspace_exam(api_app)
    client = api_app.test_client()
    resp = client.post(f"/api/exam-drafts/{eid}/updates", headers=_headers(),
                       json={"updates": [{"key": "missing", "answer": "x"}]})
    assert resp.status_code == 400
    assert "未找到题目 key" in resp.get_json()["error"]


def test_other_teacher_cannot_read_draft(api_app):
    eid = _workspace_exam(api_app, teacher_id=6)
    client = api_app.test_client()
    assert client.get(f"/api/exam-drafts/{eid}", headers=_headers()).status_code == 404


def test_enrich_queues_owned_draft(api_app):
    eid = _workspace_exam(api_app)
    client = api_app.test_client()
    with mock.patch.object(a, "_queue_exam_analysis",
                           return_value={"queued": True, "operation_id": 77}) as queue:
        resp = client.post(f"/api/exam-drafts/{eid}/enrich", headers=_headers())
    assert resp.status_code == 202
    assert resp.get_json()["operation_id"] == 77
    queue.assert_called_once_with(eid, auto_answer=True)


def test_enrich_rejects_other_teacher(api_app):
    eid = _workspace_exam(api_app, teacher_id=6)
    client = api_app.test_client()
    with mock.patch.object(a, "_queue_exam_analysis") as queue:
        resp = client.post(f"/api/exam-drafts/{eid}/enrich", headers=_headers())
    assert resp.status_code == 404
    queue.assert_not_called()


def test_enrich_conflict_when_not_queued(api_app):
    eid = _workspace_exam(api_app)
    client = api_app.test_client()
    with mock.patch.object(a, "_queue_exam_analysis",
                           return_value={"queued": False, "reason": "已有同类任务"}):
        resp = client.post(f"/api/exam-drafts/{eid}/enrich", headers=_headers())
    assert resp.status_code == 409
    assert resp.get_json()["reason"] == "已有同类任务"


def test_operation_status_is_scoped_to_identity(api_app):
    with api_app.app_context():
        db = a.get_db()
        own = db.execute(
            "INSERT INTO ai_operations(teacher_id,operation_type,status,started_at,result_json) "
            "VALUES(2,'exam_analysis','success','2026-01-01 00:00:00',?)",
            (json.dumps({"done": 3}),)).lastrowid
        other = db.execute(
            "INSERT INTO ai_operations(teacher_id,operation_type,status,started_at) "
            "VALUES(6,'exam_analysis','running','2026-01-01 00:00:00')").lastrowid
        db.commit()

    client = api_app.test_client()
    ok = client.get(f"/api/ai-operations/{own}", headers=_headers())
    assert ok.status_code == 200
    body = ok.get_json()
    assert body["status"] == "success"
    assert body["result"] == {"done": 3}
    assert client.get(f"/api/ai-operations/{other}",
                      headers=_headers()).status_code == 404


def test_read_includes_image_base64(api_app):
    eid = _workspace_exam(api_app)
    relative = _attach_stem_image(api_app, eid)
    client = api_app.test_client()
    body = client.get(f"/api/exam-drafts/{eid}", headers=_headers()).get_json()
    image = body["questions"][0]["images"]["stem"][0]
    assert image["path"] == relative
    assert image["mime"] == "image/png"
    assert base64.b64decode(image["base64"]) == PNG_1PX
    plain = client.get(f"/api/exam-drafts/{eid}?images=0",
                       headers=_headers()).get_json()
    assert "images" not in plain["questions"][0]


def test_writeback_accepts_image_base64(api_app):
    eid = _workspace_exam(api_app)
    client = api_app.test_client()
    resp = client.post(f"/api/exam-drafts/{eid}/updates", headers=_headers(),
                       json={"updates": [{"key": "q0", "images": {"answer": [
                           {"base64": base64.b64encode(PNG_1PX).decode()}]}}]})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert "answer_image" in resp.get_json()["updated_fields"]
    body = client.get(f"/api/exam-drafts/{eid}", headers=_headers()).get_json()
    image = body["questions"][0]["images"]["answer"][0]
    assert base64.b64decode(image["base64"]) == PNG_1PX
    assert os.path.isfile(os.path.join(_storage_dir(api_app), *image["path"].split("/")))


def test_writeback_clears_images_with_empty_list(api_app):
    eid = _workspace_exam(api_app)
    _attach_stem_image(api_app, eid)
    client = api_app.test_client()
    resp = client.post(f"/api/exam-drafts/{eid}/updates", headers=_headers(),
                       json={"updates": [{"key": "q0", "stem_images": []}]})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = client.get(f"/api/exam-drafts/{eid}", headers=_headers()).get_json()
    assert "images" not in body["questions"][0]


def test_writeback_rejects_invalid_image(api_app):
    eid = _workspace_exam(api_app)
    client = api_app.test_client()
    resp = client.post(f"/api/exam-drafts/{eid}/updates", headers=_headers(),
                       json={"updates": [{"key": "q0", "images": {
                           "stem": ["not-base64!!"]}}]})
    assert resp.status_code == 400
    assert "base64" in resp.get_json()["error"]
