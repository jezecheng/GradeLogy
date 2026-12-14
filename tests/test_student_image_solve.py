"""Confirmed image-solving flow, signed save draft, and personal notebook access."""

import io
import json

import app as a
from utilities import assistant


PNG = b"\x89PNG\r\n\x1a\ntransient-question-image-bytes"


def _analysis():
    return {
        "image_status": "ready", "image_note": "题干和关键条件清晰。",
        "question": "一个物体以 $2\\,\\mathrm{m/s^2}$ 加速，求 3 秒后的速度。",
        "source_no": "第 1 题", "subject": "物理", "subject_confidence": "high",
        "student_work_present": True, "student_work": "$v=at=6$",
        "work_assessment": "partial", "assessment_note": "公式思路正确，漏写单位。",
        "answer": "$6\\,\\mathrm{m/s}$", "solution": "使用 $v=v_0+at$；若初速度为 0，则 $v=6\\,\\mathrm{m/s}$。",
        "difficulty": "基础", "knowledge_tags": ["匀变速直线运动"],
        "method_tags": ["公式代入"], "core_method": "先确认初速度，再代入速度公式。",
        "save_allowed": True,
    }


def _image_request(client, *, confirm="1", data=None, filename="question.png"):
    fields = {"_csrf": "regression-token", "confirm_ai": confirm,
              "student_prompt": "请解释单位", "subject": ""}
    fields.update(data or {})
    fields["file"] = (io.BytesIO(PNG), filename)
    return client.post("/student/assistant/image-solve", data=fields,
                       headers={"X-CSRF-Token": "regression-token",
                                "Accept": "application/json"},
                       content_type="multipart/form-data")


def _save_request(client, token, *, image=PNG, confirm="1", filename="question.png"):
    return client.post(
        "/student/assistant/image-solve/save",
        data={"_csrf": "regression-token", "confirm_save": confirm,
              "draft_token": token,
              "file": (io.BytesIO(image), filename)},
        headers={"X-CSRF-Token": "regression-token", "Accept": "application/json"},
        content_type="multipart/form-data")


def test_image_analysis_requires_explicit_ai_confirmation(client_for, monkeypatch):
    client = client_for(3)
    with monkeypatch.context() as patch:
        called = []
        patch.setattr(a.llm, "resolve_config", lambda *_: {"api_url": "url", "api_key": "key", "model": "model"})
        from utilities import student_image_solver
        patch.setattr(student_image_solver, "analyze_image", lambda *args, **kwargs: called.append(args))
        response = _image_request(client, confirm="0")

    assert response.status_code == 409
    assert "确认使用 AI" in response.json["error"]
    assert called == []


def test_image_analysis_rate_limit_runs_before_the_model(teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        db.executemany(
            "INSERT INTO student_manual_question_attempts(student_id,created_at) "
            "VALUES(3,CURRENT_TIMESTAMP)", [()] * 3)
        db.commit()
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    from utilities import student_image_solver
    called = []
    monkeypatch.setattr(student_image_solver, "analyze_image",
                        lambda *args, **kwargs: called.append(args))

    response = _image_request(client_for(3))

    assert response.status_code == 429
    assert "稍等一分钟" in response.json["error"]
    assert called == []


def test_transient_analysis_saves_no_image_or_answer_until_separate_confirmation(
        teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute(
            "INSERT INTO users(id,username,password_hash,display_name,role,student_no,active) "
            "VALUES(7,'image_only_student','unused','无课程学生','student','0007',1)")
        db.commit()

    client = client_for(7)
    response_body = json.dumps(_analysis(), ensure_ascii=False)
    captured = {}

    def fake_chat(api_url, api_key, model, content, *, usage_hook=None, **kwargs):
        captured.update(content=content, kwargs=kwargs)
        if usage_hook:
            usage_hook({
                "status": "success", "attempt": 1, "stage": kwargs.get("stage"),
                "prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30,
                "call_key": "image-flow-test", "request_body": PNG,
                "response_body": b"private generated solution",
            })
        return response_body, "stop", ""

    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "test-secret", "model": "vision-model"})
    monkeypatch.setattr(a.llm, "chat", fake_chat)
    result = _image_request(client)

    assert result.status_code == 200, result.get_data(as_text=True)
    payload = result.json
    assert payload["ok"] and payload["analysis"]["save_allowed"]
    assert payload["draft_token"] and payload["draft_expires_in"] == 1800
    assert "image_url" in str(captured["content"])

    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute(
            "SELECT COUNT(*) FROM student_manual_wrong_questions WHERE student_id=7"
        ).fetchone()[0] == 0
        operation = db.execute(
            "SELECT operation_type,result_json FROM ai_operations WHERE teacher_id=7"
        ).fetchone()
        assert operation[0] == "student_image_problem_analysis"
        assert "物理" in operation[1] and "公式代入" not in operation[1]
        usage = db.execute(
            "SELECT request_path,response_path,request_sha256,response_sha256 "
            "FROM ai_usage_events WHERE operation_id=(SELECT id FROM ai_operations WHERE teacher_id=7)"
        ).fetchone()
        assert tuple(usage) == ("", "", "", "")
        assert list(db.execute(
            "SELECT id FROM student_manual_wrong_questions WHERE student_id=7")) == []
        import os
        assert not os.path.exists(os.path.join(
            a._upload_dir(), "manual_questions", "student_7"))

        unconfirmed = _save_request(client, payload["draft_token"], confirm="0")
        assert unconfirmed.status_code == 409
        assert db.execute(
            "SELECT COUNT(*) FROM student_manual_wrong_questions WHERE student_id=7"
        ).fetchone()[0] == 0

    saved = _save_request(client, payload["draft_token"])
    assert saved.status_code == 200, saved.get_data(as_text=True)
    assert saved.json["ok"] and saved.json["already_saved"] is False
    record_id = saved.json["record_id"]

    with teaching_app.app_context():
        db = a.get_db()
        row = db.execute(
            "SELECT course_id,subject,stem,answer,solution,difficulty,knowledge_tags_json,"
            "method_tags_json,core_method,student_work,work_assessment,assessment_note,image_path "
            "FROM student_manual_wrong_questions WHERE id=? AND student_id=7", (record_id,)).fetchone()
        assert row[0] is None and row[1] == "物理"
        assert row[2] == _analysis()["question"] and row[3] == _analysis()["answer"]
        assert row[5] == "基础" and json.loads(row[6]) == ["匀变速直线运动"]
        assert json.loads(row[7]) == ["公式代入"] and row[8] == _analysis()["core_method"]
        assert row[9] == _analysis()["student_work"] and row[10] == "partial"
        assert row[11] == _analysis()["assessment_note"]
        assert row[12].startswith("manual_questions/student_7/")
        assert db.execute(
            "SELECT COUNT(*) FROM student_manual_question_nodes WHERE question_id=?", (record_id,)
        ).fetchone()[0] == 0
        assert db.execute(
            "SELECT COUNT(*) FROM student_weak_points WHERE student_id=7"
        ).fetchone()[0] == 0

    repeat = _save_request(client, payload["draft_token"])
    assert repeat.status_code == 200 and repeat.json["already_saved"] is True
    assert repeat.json["record_id"] == record_id
    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT COUNT(*) FROM student_manual_wrong_questions WHERE student_id=7"
        ).fetchone()[0] == 1

    file_response = client.get(f"/files/{row[12]}")
    assert file_response.status_code == 200
    assert client_for(3).get(f"/files/{row[12]}").status_code in (403, 404)

    detail = client.get(saved.json["detail_url"])
    assert detail.status_code == 200
    assert "AI 参考答案（未核验）" in detail.text
    assert "作答参考判断（AI 生成，不是教师判定）" in detail.text
    assert "个人错题本" in detail.text
    notebook_page = client.get("/student/wrong-questions?source=manual")
    assert notebook_page.status_code == 200
    assert f'id="manual-{record_id}"' in notebook_page.text
    assert "AI 难度参考" in notebook_page.text and "公式代入" in notebook_page.text

    monkeypatch.setattr(assistant, "DB_PATH", teaching_app.config["DB_PATH"])
    notebook = assistant.my_wrong_questions(7, source="manual")
    assert notebook["summary"]["manual"] == 1
    assert notebook["questions"][0]["course"] == "个人错题本"
    reference = assistant.my_library_question(7, saved.json["detail_url"])
    assert reference["question_id"] == record_id
    assert reference["student_work_assessment"] == "partial"


def test_signed_analysis_cannot_be_changed_replayed_by_another_student_or_saved_with_new_image(
        teaching_app, client_for, monkeypatch):
    client = client_for(3)
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "key", "model": "model"})
    from utilities import student_image_solver
    monkeypatch.setattr(student_image_solver, "analyze_image", lambda *args, **kwargs: (_analysis(), ""))
    result = _image_request(client)
    assert result.status_code == 200
    token = result.json["draft_token"]

    tampered = _save_request(client, token + "x")
    assert tampered.status_code == 400
    changed_image = _save_request(client, token, image=PNG + b"changed")
    assert changed_image.status_code == 409
    other_student = _save_request(client_for(4), token)
    assert other_student.status_code == 403
    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT COUNT(*) FROM student_manual_wrong_questions WHERE image_analysis_id<>''"
        ).fetchone()[0] == 0
