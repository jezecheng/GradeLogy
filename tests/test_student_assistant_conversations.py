"""Student-owned assistant conversation history persists text, never image files."""

import json

import app as a


CSRF = {"X-CSRF-Token": "regression-token", "Accept": "application/json"}


def test_history_autosave_is_student_scoped_and_strips_image_payload_fields(
        teaching_app, client_for):
    client = client_for(3)
    messages = [
        {"role": "user", "content": "请帮我讲这道图片题。", "image_base64": "NO_STORE"},
        {"role": "assistant", "content": "答案概览", "answer_model": "deepseek/flash",
         "image_solve_analysis": {
             "image_status": "ready", "question": "求 x。", "subject": "数学",
             "difficulty": 3.5, "answer": "x=2", "solution": "推导步骤。",
             "knowledge_tags": ["函数"], "method_tags": ["代入"],
             "subquestions": [{"label": "（1）", "difficulty": 2.5,
                               "knowledge_tags": ["一次函数"],
                               "method_tags": ["坐标法"]}],
             "original_image": "NO_STORE", "draft_token": "NO_STORE",
         }},
    ]
    created = client.post("/student/assistant/conversations", json={"messages": messages},
                          headers=CSRF)

    assert created.status_code == 201, created.get_data(as_text=True)
    conversation_id = created.json["conversation_id"]
    assert created.json["title"] == "求 x。"

    rows = client.get("/student/assistant/conversations", headers=CSRF).json["conversations"]
    assert len(rows) == 1 and rows[0]["id"] == conversation_id
    loaded = client.get(f"/student/assistant/conversations/{conversation_id}", headers=CSRF)
    assert loaded.status_code == 200
    analysis = loaded.json["messages"][1]["image_solve_analysis"]
    assert analysis["question"] == "求 x。"
    assert analysis["subquestions"][0]["knowledge_tags"] == ["一次函数"]
    stored = json.dumps(loaded.json, ensure_ascii=False)
    assert "NO_STORE" not in stored
    assert "original_image" not in stored and "draft_token" not in stored

    other_student = client_for(4)
    assert other_student.get(
        f"/student/assistant/conversations/{conversation_id}", headers=CSRF).status_code == 404
    assert other_student.delete(
        f"/student/assistant/conversations/{conversation_id}", headers=CSRF).status_code == 404

    update = client.put(
        f"/student/assistant/conversations/{conversation_id}",
        json={"messages": messages + [{"role": "user", "content": "继续解释第二步。"}]},
        headers=CSRF)
    assert update.status_code == 200
    assert len(client.get(
        f"/student/assistant/conversations/{conversation_id}", headers=CSRF).json["messages"]) == 3

    deleted = client.delete(
        f"/student/assistant/conversations/{conversation_id}", headers=CSRF)
    assert deleted.status_code == 200
    assert client.get("/student/assistant/conversations", headers=CSRF).json["conversations"] == []

    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT COUNT(*) FROM student_manual_wrong_questions WHERE student_id=3"
        ).fetchone()[0] == 0


def test_history_rejects_empty_messages_and_requires_csrf(client_for):
    client = client_for(3)

    empty = client.post("/student/assistant/conversations", json={"messages": []}, headers=CSRF)
    no_csrf = client.post("/student/assistant/conversations", json={"messages": [
        {"role": "user", "content": "问一个问题"}]} )

    assert empty.status_code == 400
    assert no_csrf.status_code == 401
