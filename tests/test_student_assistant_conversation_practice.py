"""Owner-scoped conversational practice keeps answer snapshots server-side until submission."""

import json

import app as a
from utilities import practice_service


TAG = "对话练习专属合成知识点"
ANSWER = "合成参考答案（发送作答前不可见）"
SOLUTION = "合成解析（发送作答前不可见）"


def _seed_practice_range(teaching_app):
    question = {
        "key": "assistant-chat-practice-q1", "no": "1", "source_no": "1",
        "stem": "合成题：请写出 2 + 3 的值。", "answer": ANSWER,
        "solution": SOLUTION, "tags": [TAG], "subquestions": [],
    }
    with teaching_app.app_context():
        db = a.get_db()
        db.execute(
            "INSERT INTO student_weak_points(student_id,course_id,tag,source_submission_id,"
            "wrong_count,total_count) VALUES(3,10,?,0,1,1)", (TAG,))
        db.execute(
            "INSERT INTO exam_publications(exam_id,teacher_id,md_content,html_content,content_hash,"
            "visibility,include_answers,include_solutions,questions_json) "
            "VALUES(50,2,'','',?,'students',1,1,?)",
            ("assistant-chat-practice-publication", json.dumps([question], ensure_ascii=False)))
        db.commit()


def test_conversation_serializer_preserves_only_bounded_practice_state():
    messages, error = a._student_assistant_history_messages([
        {"role": "assistant", "content": "题干", "practice_session_id": 12,
         "practice_item_index": 2, "practice_state": "awaiting_answer",
         "answer": ANSWER},
        {"role": "user", "content": "我的答案", "practice_session_id": True,
         "practice_item_index": -1, "practice_state": "forged"},
    ])

    assert error == ""
    assert messages[0]["practice_session_id"] == 12
    assert messages[0]["practice_item_index"] == 2
    assert messages[0]["practice_state"] == "awaiting_answer"
    assert "answer" not in messages[0]
    assert not {"practice_session_id", "practice_item_index", "practice_state"}.intersection(messages[1])


def test_conversation_serializer_keeps_batch_positions_but_never_image_payloads():
    messages, error = a._student_assistant_history_messages([
        {"role": "assistant", "content": "第 2 张题图的解答。",
         "image_batch_position": 2, "image_batch_total": 3,
         "image_data": "data:image/png;base64,private-image",
         "image": "blob:private-image", "file": "private-image"},
        {"role": "assistant", "content": "无效位置", "image_batch_position": 4,
         "image_batch_total": 3},
    ])

    assert error == ""
    assert messages[0]["image_batch_position"] == 2
    assert messages[0]["image_batch_total"] == 3
    assert not {"image_data", "image", "file"}.intersection(messages[0])
    assert not {"image_batch_position", "image_batch_total"}.intersection(messages[1])


def test_chat_practice_state_round_trips_with_conversation_history(client_for):
    client = client_for(3)
    created = client.post(
        "/student/assistant/conversations",
        json={"messages": [
            {"role": "user", "content": "我要练函数。"},
            {"role": "assistant", "content": "合成题干，不含答案。",
             "practice_session_id": 17, "practice_item_index": 1,
             "practice_state": "awaiting_answer", "answer": ANSWER},
        ]},
        headers={"X-CSRF-Token": "regression-token"})

    assert created.status_code == 201
    loaded = client.get(
        f"/student/assistant/conversations/{created.json['conversation_id']}")
    assert loaded.status_code == 200
    message = loaded.json["messages"][1]
    assert message["practice_session_id"] == 17
    assert message["practice_item_index"] == 1
    assert message["practice_state"] == "awaiting_answer"
    assert "answer" not in message


def test_chat_practice_options_are_owned_and_start_keeps_answer_server_side(
        teaching_app, client_for, monkeypatch):
    _seed_practice_range(teaching_app)
    student = client_for(3)
    monkeypatch.setattr(a.llm, "chat", lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("chat practice range setup must not call a model")))

    options = student.get("/student/assistant/practice/options")
    assert options.status_code == 200
    assert options.headers["Cache-Control"] == "private, no-store"
    selected = next(item for item in options.json["options"] if item["title"] == TAG)
    assert selected["course_id"] == 10
    assert "answer" not in json.dumps(selected, ensure_ascii=False)
    with teaching_app.app_context():
        initial_notebook_count = a.get_db().execute(
            "SELECT COUNT(*) FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0]

    mismatch = student.post(
        "/student/assistant/practice/start",
        json={"course_id": 11, "group_key": selected["group_key"]},
        headers={"X-CSRF-Token": "regression-token"})
    assert mismatch.status_code == 404

    started = student.post(
        "/student/assistant/practice/start",
        json={"course_id": 10, "group_key": selected["group_key"]},
        headers={"X-CSRF-Token": "regression-token"})
    assert started.status_code == 200, started.get_json()
    assert started.headers["Cache-Control"] == "private, no-store"
    assert started.json["ai_used"] is False
    item = started.json["item"]
    assert item["stem"] == "合成题：请写出 2 + 3 的值。"
    assert "answer" not in item and "solution" not in item
    assert ANSWER not in started.get_data(as_text=True)
    assert SOLUTION not in started.get_data(as_text=True)

    session_id = started.json["session_id"]
    stranger = client_for(4).get(
        f"/student/assistant/practice/{session_id}/current")
    assert stranger.status_code == 404
    before = student.get(f"/student/assistant/practice/{session_id}/current")
    assert before.status_code == 200
    assert "answer" not in before.json["item"]
    assert ANSWER not in before.get_data(as_text=True)
    wrong_index = student.post(
        f"/student/assistant/practice/{session_id}/answer",
        json={"item_index": item["item_index"] + 1, "answer": "5", "self_judge": "right"},
        headers={"X-CSRF-Token": "regression-token"})
    assert wrong_index.status_code == 409
    stranger_answer = client_for(4).post(
        f"/student/assistant/practice/{session_id}/answer",
        json={"item_index": item["item_index"], "answer": "5", "self_judge": "right"},
        headers={"X-CSRF-Token": "regression-token"})
    assert stranger_answer.status_code == 404

    submitted = student.post(
        f"/student/assistant/practice/{session_id}/answer",
        json={"item_index": item["item_index"], "answer": "5", "self_judge": "right"},
        headers={"X-CSRF-Token": "regression-token"})
    assert submitted.status_code == 200, submitted.get_json()
    feedback = submitted.json["item"]
    assert feedback["reference_answer"] == ANSWER
    assert feedback["solution"] == SOLUTION
    assert feedback["my_answer"] == "5"
    assert submitted.json["all_answered"] is True
    assert submitted.json["already_submitted"] is False
    completed = student.get(f"/student/assistant/practice/{session_id}/current")
    assert completed.status_code == 200
    assert completed.json["item"]["done"] is True
    assert "reference_answer" not in completed.json["item"]

    retry = student.post(
        f"/student/assistant/practice/{session_id}/answer",
        json={"item_index": item["item_index"], "answer": "5", "self_judge": "right"},
        headers={"X-CSRF-Token": "regression-token"})
    assert retry.status_code == 200
    assert retry.json["already_submitted"] is True
    conflict = student.post(
        f"/student/assistant/practice/{session_id}/answer",
        json={"item_index": item["item_index"], "answer": "6", "self_judge": "wrong"},
        headers={"X-CSRF-Token": "regression-token"})
    assert conflict.status_code == 409

    with teaching_app.app_context():
        db = a.get_db()
        session = db.execute(
            "SELECT status FROM student_practice_sessions WHERE id=?", (session_id,)).fetchone()
        assert session["status"] == "done"
        # Finishing this chat flow does not automatically collect the self-marked item.
        assert db.execute(
            "SELECT COUNT(*) FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0] == initial_notebook_count


def test_chat_practice_end_does_not_collect_unanswered_questions(teaching_app, client_for):
    _seed_practice_range(teaching_app)
    student = client_for(3)
    selected = next(item for item in student.get(
        "/student/assistant/practice/options").json["options"] if item["title"] == TAG)
    started = student.post(
        "/student/assistant/practice/start",
        json={"course_id": 10, "group_key": selected["group_key"]},
        headers={"X-CSRF-Token": "regression-token"})
    session_id = started.get_json()["session_id"]

    ended = student.post(
        f"/student/assistant/practice/{session_id}/end", json={},
        headers={"X-CSRF-Token": "regression-token"})

    assert ended.status_code == 200
    with teaching_app.app_context():
        db = a.get_db()
        row = db.execute(
            "SELECT status FROM student_practice_sessions WHERE id=?", (session_id,)).fetchone()
        assert row["status"] == "abandoned"
        item = practice_service.get_chat_item(db, session_id, student_id=3)
        assert item["done"] is True


def test_legacy_finish_cannot_auto_collect_chat_practice_self_ratings(teaching_app, client_for):
    _seed_practice_range(teaching_app)
    student = client_for(3)
    option = next(item for item in student.get(
        "/student/assistant/practice/options").json["options"] if item["title"] == TAG)
    started = student.post(
        "/student/assistant/practice/start",
        json={"course_id": 10, "group_key": option["group_key"]},
        headers={"X-CSRF-Token": "regression-token"})
    session_id = started.json["session_id"]
    item_index = started.json["item"]["item_index"]
    with teaching_app.app_context():
        initial_count = a.get_db().execute(
            "SELECT COUNT(*) FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0]

    saved = student.post(
        f"/student/practice/sessions/{session_id}/items/{item_index}/save",
        json={"my_answer": "5", "my_judge": "wrong"},
        headers={"X-CSRF-Token": "regression-token"})
    assert saved.status_code == 200
    finished = student.post(
        f"/student/practice/sessions/{session_id}/finish", json={},
        headers={"X-CSRF-Token": "regression-token"})
    assert finished.status_code == 200
    summary_page = student.get(f"/student/practice/sessions/{session_id}?mode=summary")
    assert "对话练习自评不会自动加入错题本" in summary_page.text

    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT COUNT(*) FROM student_bank_question_reviews WHERE student_id=3").fetchone()[0] == initial_count
