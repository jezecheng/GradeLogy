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


def test_conversation_revision_rejects_stale_updates_and_deletes(client_for):
    client = client_for(3)
    created = client.post("/student/assistant/conversations", json={
        "messages": [{"role": "user", "content": "第一轮内容"}],
    }, headers=CSRF)
    assert created.status_code == 201
    conversation_id = created.json["conversation_id"]
    assert created.json["version"] == 1

    first_update = client.put(
        f"/student/assistant/conversations/{conversation_id}",
        json={"version": 1, "messages": [
            {"role": "user", "content": "第一轮内容"},
            {"role": "assistant", "content": "另一个标签页的新回答"},
        ]}, headers=CSRF)
    assert first_update.status_code == 200
    assert first_update.json["version"] == 2

    stale_update = client.put(
        f"/student/assistant/conversations/{conversation_id}",
        json={"version": 1, "messages": [
            {"role": "user", "content": "第一轮内容"},
            {"role": "assistant", "content": "旧标签页的旧回答"},
        ]}, headers=CSRF)
    assert stale_update.status_code == 409
    assert stale_update.json["version"] == 2
    assert "其他标签页更新" in stale_update.json["error"]
    stored = client.get(f"/student/assistant/conversations/{conversation_id}", headers=CSRF)
    assert stored.json["messages"][1]["content"] == "另一个标签页的新回答"
    assert stored.json["version"] == 2

    stale_delete = client.delete(
        f"/student/assistant/conversations/{conversation_id}",
        json={"version": 1}, headers=CSRF)
    assert stale_delete.status_code == 409
    current_delete = client.delete(
        f"/student/assistant/conversations/{conversation_id}",
        json={"version": 2}, headers=CSRF)
    assert current_delete.status_code == 200


def test_conversation_rename_preserves_messages_and_checks_revision(client_for):
    client = client_for(3)
    created = client.post("/student/assistant/conversations", json={
        "messages": [
            {"role": "user", "content": "请讲解一次函数。"},
            {"role": "assistant", "content": "先看斜率。"},
        ],
    }, headers=CSRF)
    conversation_id = created.json["conversation_id"]

    renamed = client.put(
        f"/student/assistant/conversations/{conversation_id}",
        json={"title": "一次函数复习", "version": 1}, headers=CSRF)
    assert renamed.status_code == 200
    assert renamed.json["title"] == "一次函数复习"
    assert renamed.json["version"] == 2

    loaded = client.get(
        f"/student/assistant/conversations/{conversation_id}", headers=CSRF)
    assert loaded.json["title"] == "一次函数复习"
    assert [message["content"] for message in loaded.json["messages"]] == [
        "请讲解一次函数。", "先看斜率。"]

    stale_rename = client.put(
        f"/student/assistant/conversations/{conversation_id}",
        json={"title": "旧标签名", "version": 1}, headers=CSRF)
    assert stale_rename.status_code == 409
    assert client.get(
        f"/student/assistant/conversations/{conversation_id}",
        headers=CSRF).json["title"] == "一次函数复习"

    missing_version = client.put(
        f"/student/assistant/conversations/{conversation_id}",
        json={"title": "没有版本号"}, headers=CSRF)
    assert missing_version.status_code == 400
