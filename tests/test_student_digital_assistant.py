"""Student Digital Assistant entry, scoped learning data, and image capture."""

import io
import json
from unittest import mock

import app as a
from utilities import assistant, student_manual_questions as manual


def test_student_assistant_context_and_main_entry_are_student_scoped(
        teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE courses SET subject='物理' WHERE id=10")
        db.execute("UPDATE courses SET subject='数学' WHERE id=11")
        db.commit()

    response = client_for(3).get("/student/assistant/context")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["courses"] == [{"id": 10, "name": "合成课程", "subject": "物理"}]
    assert payload["subjects"] == ["物理"]
    assert payload["max_upload_mb"] > 0

    html = client_for(3).get("/student").get_data(as_text=True)
    assert 'data-open-student-assistant' in html
    assert 'id="assistant-image-drop"' in html
    assert 'id="assistant-image-course"' in html
    assert 'id="assistant-analyze-subject"' in html
    teacher_page = client_for(2).get("/teacher").get_data(as_text=True)
    assert 'id="assistant-image-drop"' not in teacher_page
    assert client_for(2).get("/student/assistant/context").status_code == 403


def test_manual_image_upload_keeps_description_as_private_recall_note(
        teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE courses SET subject='物理' WHERE id=10")
        db.commit()
    client = client_for(3)
    image = (io.BytesIO(b"\x89PNG\r\n\x1a\nassistant-image-question"), "question.png")
    with mock.patch.object(a, "_student_manual_ai_teacher",
                           return_value=(2, ("https://offline.example/v1", "key", "test-model"), "")), \
            mock.patch.object(manual, "extract_single_question", return_value=(
                {"stem": "一道关于欧姆定律的题", "source_no": "4"}, "")), \
            mock.patch.object(manual, "generate_solution", return_value=(
                {"answer": "2 A", "solution": "用 I=U/R。"}, "")):
        response = client.post(
            "/student/manual-wrong-question/upload",
            data={"_csrf": "regression-token", "course_id": "10",
                  "description": "我把电阻和电流的关系记反了。", "file": image},
            headers={"X-CSRF-Token": "regression-token", "Accept": "application/json"},
            content_type="multipart/form-data")

    assert response.status_code == 200, response.get_data(as_text=True)
    question = response.get_json()["question"]
    assert question["assistant_context"]["source_label"] == "自主录题"
    assert question["assistant_context"]["url"] == question["detail_url"]
    assert question["assistant_context"]["saveUrlTemplate"] == "/student/practice-questions/0/save"
    with teaching_app.app_context():
        note = a.get_db().execute(
            "SELECT student_answer,recall_status,error_reason FROM student_wrong_question_notes "
            "WHERE student_id=3 AND source_type='manual' AND source_key=?",
            (f"manual:{question['id']}",)).fetchone()
    assert tuple(note) == ("", "unsure", "我把电阻和电流的关系记反了。")


def test_single_subject_weak_point_query_is_owner_and_subject_scoped(
        teaching_app, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE courses SET subject='物理' WHERE id=10")
        db.execute("UPDATE courses SET subject='数学' WHERE id=11")
        db.executemany(
            "INSERT INTO student_weak_points(student_id,course_id,graph_id,node_id,tag,node_name,"
            "definition,status,wrong_count,partial_count,right_count,total_count) "
            "VALUES(?,?,?,?,?,?,?,'weak',?,?,?,?)",
            [(3, 10, 90, 901, "欧姆定律", "欧姆定律", "電流、電压和电阻的关系", 2, 1, 1, 4),
             (4, 10, 90, 902, "受力分析", "受力分析", "分析物体受到的力", 3, 0, 0, 3),
             (5, 11, 91, 903, "函数", "函数", "函数关系", 4, 0, 0, 4)])
        db.commit()
    monkeypatch.setattr(assistant, "DB_PATH", teaching_app.config["DB_PATH"])

    result = assistant.my_weak_points(3, "物理")

    assert result["subject"] == "物理"
    assert result["summary"]["weak"] == 1
    assert [item["title"] for item in result["points"]] == ["欧姆定律"]
    assert result["points"][0]["error_rate"] == 62
    assert assistant.my_weak_points(3, "数学")["points"] == []
    assert assistant.my_weak_points(5, "数学")["points"][0]["title"] == "函数"


def test_student_wrong_question_query_can_filter_manual_by_subject(
        teaching_app, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE courses SET subject='物理' WHERE id=10")
        question_id = db.execute(
            "INSERT INTO student_manual_wrong_questions(student_id,course_id,subject,source_no,stem) "
            "VALUES(3,10,'物理','7','欧姆定律题')").lastrowid
        db.commit()
    monkeypatch.setattr(assistant, "DB_PATH", teaching_app.config["DB_PATH"])

    result = assistant.my_wrong_questions(3, source="manual", subject="物理")

    assert result["summary"]["manual"] == 1
    assert result["questions"][0]["source_type"] == "manual"
    assert result["questions"][0]["record_id"] == question_id
    assert result["questions"][0]["verdict"] == ""
    assert assistant.my_wrong_questions(3, source="manual", subject="数学")["summary"]["total"] == 0


def test_assistant_chat_revalidates_checked_items_before_sharing_context(
        teaching_app, client_for, monkeypatch):
    captured = {}
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "test-key", "model": "test-model"})

    def reply(*args, student_context=None, **kwargs):
        captured["context"] = student_context
        return "我会基于这道本人可见的作业错题分析。", [], ""

    monkeypatch.setattr(a.assistant, "reply", reply)
    payload = {"messages": [{"role": "user", "content": "请分析我勾选的这道错题。"}],
               "selected_questions": [{"source_type": "homework", "record_id": 40}]}
    response = client_for(3).post(
        "/assistant/chat", json=payload, headers={"X-CSRF-Token": "regression-token"})

    assert response.status_code == 200, response.get_data(as_text=True)
    assert captured["context"][0]["source"] == "作业错题"
    assert captured["context"][0]["no"] == "1"
    assert captured["context"][0]["url"].startswith("/student/wrong-question/homework/40")
    denied = client_for(5).post(
        "/assistant/chat", json=payload, headers={"X-CSRF-Token": "regression-token"})
    assert denied.status_code == 404


def test_assistant_wrong_question_results_include_structured_selection_context(
        teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        question_id = db.execute(
            "INSERT INTO student_manual_wrong_questions(student_id,course_id,subject,source_no,stem) "
            "VALUES(3,10,'物理','8','家庭电路题')").lastrowid
        db.commit()
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "test-key", "model": "test-model"})

    def reply(*args, **kwargs):
        result = assistant.my_wrong_questions(3, source="manual")
        return "找到一道自主录题。", [{"tool": "my_wrong_questions",
                                      "result": json.dumps(result, ensure_ascii=False)}], ""

    monkeypatch.setattr(a.assistant, "reply", reply)
    response = client_for(3).post(
        "/assistant/chat", json={"messages": [{"role": "user", "content": "查询我的自主录题错题"}]},
        headers={"X-CSRF-Token": "regression-token"})

    assert response.status_code == 200, response.get_data(as_text=True)
    selections = response.get_json()["selections"]["items"]
    assert len(selections) == 1
    assert selections[0]["source_type"] == "manual"
    assert selections[0]["record_id"] == question_id
    assert selections[0]["context"]["url"] == f"/student/wrong-question/manual/{question_id}"


def test_assistant_accepts_long_student_descriptions_without_silent_truncation(
        client_for, monkeypatch):
    monkeypatch.setattr(a.llm, "resolve_config", lambda *_: {
        "api_url": "https://offline.example/v1", "api_key": "test-key", "model": "test-model"})
    monkeypatch.setattr(a.assistant, "reply", lambda *args, **kwargs: ("收到，我先整理你的思路。", [], ""))
    text = "我在做一道数学题时，先尝试整理条件，然后检查推导。" * 120
    response = client_for(3).post(
        "/assistant/chat", json={"messages": [{"role": "user", "content": text}]},
        headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200
    too_long = client_for(3).post(
        "/assistant/chat", json={"messages": [{"role": "user", "content": "题目 " + "x" * 8000}]},
        headers={"X-CSRF-Token": "regression-token"})
    assert too_long.status_code == 400
    assert "分几次描述" in too_long.get_json()["error"]
