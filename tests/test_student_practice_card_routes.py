"""Offline tests for confirmed-error card generation and explicit adoption."""

import json
import secrets

import app as a
import student_practice_card_routes as card_routes


_PRIVATE_ANSWER = "绝不写入卡片快照的合成私有作答"


def _confirmed_event(db, student_id=3, status="confirmed"):
    variant_id = db.execute(
        "INSERT INTO student_variant_questions"
        "(student_id,source_type,source_record_id,subject,title,question_type,"
        "tested_concepts_json,stem,answer,solution,saved_at) "
        "VALUES(3,'manual',810,'英语','合成错因卡题','grammar','[\"时态\"]',"
        "'合成变式题干','正确答案','参考解析',CURRENT_TIMESTAMP)"
    ).lastrowid
    attempt_id = db.execute(
        "INSERT INTO student_variant_attempts"
        "(student_id,variant_id,idempotency_key,request_hash,answer_text,status,verdict,"
        "feedback_json,completed_at) VALUES(?,?,?,'request-hash',?,'completed','incorrect',?,"
        "CURRENT_TIMESTAMP)",
        (student_id, variant_id, f"card-attempt-{student_id}-{variant_id}", _PRIVATE_ANSWER,
         json.dumps({"possible_error": "合成 AI 错因提示"}, ensure_ascii=False)),
    ).lastrowid
    error_event_id = db.execute(
        "INSERT INTO student_practice_error_events"
        "(student_id,attempt_id,variant_id,subject,question_type,concepts_json,source_type,"
        "source_record_id,category,candidate_text,student_text,status,confirmed_at) "
        "VALUES(?,?,?,'英语','grammar','[\"时态\"]','manual',810,'method',"
        "'合成 AI 错因提示','我确认是忘了检查时态',?,CURRENT_TIMESTAMP)",
        (student_id, attempt_id, variant_id, status),
    ).lastrowid
    return error_event_id, variant_id, attempt_id


def _post(client, url, payload):
    return client.post(url, json=payload, headers={"X-CSRF-Token": "regression-token"})


def _enable_ai(monkeypatch):
    monkeypatch.setattr(
        a, "_student_manual_ai_teacher",
        lambda _db, _student_id, _course_id: (
            2, ("https://offline.invalid/v1", "synthetic-secret", "synthetic-model"), ""))


def test_card_suggestion_requires_confirmed_owned_error(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        pending_id, _, _ = _confirmed_event(db, status="pending")
        confirmed_id, _, _ = _confirmed_event(db)
        db.commit()
    url = f"/student/practice-errors/{confirmed_id}/card-suggestions"
    assert _post(client_for(4), url, {}).status_code == 404
    assert _post(client_for(3), f"/student/practice-errors/{pending_id}/card-suggestions", {}).status_code == 404
    missing_csrf = client_for(3).post(url, json={})
    assert missing_csrf.status_code in (400, 401, 403)


def test_two_stage_generation_and_explicit_adoption_store_private_answer_free_lineage(
        teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        event_id, variant_id, _ = _confirmed_event(db)
        db.commit()
    _enable_ai(monkeypatch)
    observed = {}

    def judge(question, note, matches, *_args, **_kwargs):
        observed["judge_note"] = dict(note)
        return [], ["一般过去时的时间标志词"], ""

    def generate(question, note, matches, *_args, **kwargs):
        observed["generate_note"] = dict(note)
        observed["uncovered"] = kwargs.get("uncovered_points")
        return ([{"front": "看到 yesterday 应使用什么时态？",
                  "back": "一般过去时。", "tags": "时态 过去时",
                  "kind": "error", "reason": "回忆时间标志词", "confidence": 0.9}], "")

    monkeypatch.setattr(card_routes.card_suggestions, "judge_system_card_matches", judge)
    monkeypatch.setattr(card_routes.card_suggestions, "generate_card_suggestions", generate)
    url = f"/student/practice-errors/{event_id}/card-suggestions"
    client = client_for(3)
    staged = _post(client, url, {})
    assert staged.status_code == 200
    assert staged.headers["Cache-Control"] == "private, no-store"
    assert staged.json["stage_token"]
    assert observed["judge_note"]["student_answer"] == _PRIVATE_ANSWER

    generated = _post(client, url + "/generate",
                      {"stage_token": staged.json["stage_token"]})
    assert generated.status_code == 200
    assert generated.json["cards"][0]["category"] == "solution_step"
    assert observed["generate_note"]["student_answer"] == _PRIVATE_ANSWER
    assert observed["uncovered"] == ["一般过去时的时间标志词"]
    assert _post(client, url + "/generate",
                 {"stage_token": staged.json["stage_token"]}).status_code == 409

    adopt_url = f"/student/practice-errors/{event_id}/cards/adopt"
    payload = {
        "front": generated.json["cards"][0]["front"],
        "back": generated.json["cards"][0]["back"],
        "tags": generated.json["cards"][0]["tags"],
        "category": generated.json["cards"][0]["category"],
        "deck_id": 0,
    }
    foreign = _post(client_for(4), adopt_url, payload)
    assert foreign.status_code == 404
    adopted = _post(client, adopt_url, payload)
    assert adopted.status_code == 200 and adopted.json["duplicate"] is False
    repeated = _post(client, adopt_url, payload)
    assert repeated.json["duplicate"] is True
    with teaching_app.app_context():
        db = a.get_db()
        note = db.execute(
            "SELECT n.category,n.source_type,n.source_id,n.part_key,n.source_hash,"
            "n.source_snapshot_json,d.scope,d.owner_id "
            "FROM flashcard_notes n JOIN flashcard_decks d ON d.id=n.deck_id "
            "WHERE n.source_type='practice_error' AND n.source_id=?", (event_id,)
        ).fetchone()
        assert note["category"] == "solution_step"
        assert note["part_key"] == f"variant:{variant_id}"
        assert note["source_hash"]
        assert (note["scope"], note["owner_id"]) == ("personal", 3)
        snapshot = note["source_snapshot_json"]
        assert _PRIVATE_ANSWER not in snapshot
        assert "我确认是忘了检查时态" in snapshot


def test_fully_covered_confirmed_error_does_not_offer_duplicate_personal_suggestion(
        teaching_app, client_for, monkeypatch):
    with teaching_app.app_context():
        db = a.get_db()
        event_id, _, _ = _confirmed_event(db)
        db.commit()
    _enable_ai(monkeypatch)
    monkeypatch.setattr(
        card_routes.card_suggestions, "judge_system_card_matches",
        lambda *_args, **_kwargs: ([{
            "card_id": 123, "front": "系统已有完整错因卡", "back": "系统卡背面",
            "ai_confirmed": True, "ai_coverage": "full", "ai_confidence": 0.98,
        }], [], ""))
    client = client_for(3)
    response = _post(client, f"/student/practice-errors/{event_id}/card-suggestions", {})
    assert response.status_code == 200
    assert response.json["fully_covered"] is True
    assert "stage_token" not in response.json
    assert "不生成个人卡片建议" in response.json["notice"]


def test_adoption_validates_card_fields_and_personal_deck_ownership(
        teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        event_id, _, _ = _confirmed_event(db)
        foreign_deck = db.execute(
            "INSERT INTO flashcard_decks(scope,owner_id,name) "
            "VALUES('personal',4,'其他学生卡组')").lastrowid
        db.commit()
    url = f"/student/practice-errors/{event_id}/cards/adopt"
    base = {"front": "问题", "back": "答案", "category": "common_mistake"}
    invalid = _post(client_for(3), url, {**base, "category": "not-controlled"})
    assert invalid.status_code == 400
    foreign_deck_response = _post(client_for(3), url, {**base, "deck_id": foreign_deck})
    assert foreign_deck_response.status_code == 403


def test_personal_cards_page_filters_category_and_shows_practice_lineage(
        teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        deck_id = db.execute(
            "INSERT INTO flashcard_decks(scope,owner_id,name,subject) "
            "VALUES('personal',3,'练习错因知识卡','英语')").lastrowid
        note_id = db.execute(
            "INSERT INTO flashcard_notes"
            "(deck_id,front_html,back_html,source,category,source_type,source_id,"
            "part_key,source_hash,source_snapshot_json) "
            "VALUES(?, '如何避免时态错误？','检查时间标志词。','manual',"
            "'common_mistake','practice_error',88,'variant:99','lineage-hash',"
            "'{\"variant_id\":99}')", (deck_id,)
        ).lastrowid
        db.execute(
            "INSERT INTO flashcards(note_id,deck_id,front_html,back_html,content_hash,uid) "
            "VALUES(?,?,? ,?,'card-hash',?)",
            (note_id, deck_id, "如何避免时态错误？", "检查时间标志词。", secrets.token_hex(12)),
        )
        other_note = db.execute(
            "INSERT INTO flashcard_notes(deck_id,front_html,back_html,source,category) "
            "VALUES(?, '另一类别的正面','另一类别的背面','manual','strategy')", (deck_id,)
        ).lastrowid
        db.execute(
            "INSERT INTO flashcards(note_id,deck_id,front_html,back_html,content_hash,uid) "
            "VALUES(?,?,? ,?,'other-card-hash',?)",
            (other_note, deck_id, "另一类别的正面", "另一类别的背面", secrets.token_hex(12)),
        )
        db.commit()

    response = client_for(3).get(
        "/student/cards?source=personal&card_category=common_mistake")
    assert response.status_code == 200
    assert "如何避免时态错误？" in response.get_data(as_text=True)
    assert "易错辨析" in response.get_data(as_text=True)
    assert "返回来源练习" in response.get_data(as_text=True)
    assert "另一类别的正面" not in response.get_data(as_text=True)


def test_practice_library_renders_recent_confirmed_card_actions(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        _, variant_id, _ = _confirmed_event(db)
        db.commit()
    response = client_for(3).get("/student/practice-questions")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "已确认错因 · 个人知识卡" in html
    assert "合成错因卡题" in html
    assert "从已确认错因创建个人知识卡" in html
    assert "/student/practice-errors/1/card-suggestions" in html
    direct = client_for(3).get(f"/student/practice-questions?variant_id={variant_id}")
    assert direct.status_code == 200
    assert f"个人练习题 #{variant_id}" in direct.get_data(as_text=True)
