"""错题建卡建议：系统卡匹配、AI 候选、采用与限流。"""
import json
from unittest import mock

import app as a
from utilities import card_suggestions


def _manual_question(db, student_id=3, subject="物理", stem="家庭电路中开关应接在哪一侧？"):
    cursor = db.execute(
        "INSERT INTO student_manual_wrong_questions(student_id,course_id,subject,stem) "
        "VALUES(?,10,?,?)", (student_id, subject, stem))
    return cursor.lastrowid


def _answer_note(db, question_id, student_id=3, source_type="manual",
                 figure_complexity="none", answer="接在火线一侧"):
    db.execute(
        "INSERT INTO student_wrong_question_notes(student_id,source_type,source_key,"
        "student_answer,recall_status,figure_complexity,error_reason) VALUES(?,?,?,?,?,?,?)",
        (student_id, source_type, f"{source_type}:{question_id}", answer,
         "remembered", figure_complexity, "把开关接在了零线"))


def _system_card(db, tags="家庭电路 安全用电"):
    deck = db.execute(
        "INSERT INTO flashcard_decks(scope,name,subject,course_id,status) "
        "VALUES('system','家庭电路系统卡组','物理',10,'published')").lastrowid
    note = db.execute(
        "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source) VALUES(?,?,?,?,'system')",
        (deck, "家庭电路中开关应接在哪一侧？", "火线一侧。", tags)).lastrowid
    return db.execute(
        "INSERT INTO flashcards(note_id,deck_id,template,front_html,back_html,content_hash,uid,position) "
        "VALUES(?,?,'basic',?,?,?,?,1)",
        (note, deck, "家庭电路中开关应接在哪一侧？", "火线一侧。", "system-hash-1", "uid-1")).lastrowid


def test_match_system_cards_requires_visibility_and_scores_tags(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        _system_card(db)
        db.commit()
        visible = card_suggestions.match_system_cards(
            db, 3, "物理", ["家庭电路"], "家庭电路中开关应接在哪一侧？")
        hidden = card_suggestions.match_system_cards(
            db, 5, "物理", ["家庭电路"], "家庭电路中开关应接在哪一侧？")
    assert visible and visible[0]["deck_name"] == "家庭电路系统卡组"
    assert "标签匹配" in visible[0]["reason"]
    assert hidden == []


def test_match_system_cards_includes_unjoined_global_but_not_unselected_course(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        global_deck = db.execute(
            "INSERT INTO flashcard_decks(scope,name,subject,status) "
            "VALUES('system','全局公开卡组','物理','published')").lastrowid
        note = db.execute(
            "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source) "
            "VALUES(?,?,?,?, 'system')",
            (global_deck, "全局候选题干", "全局答案", "家庭电路")).lastrowid
        db.execute(
            "INSERT INTO flashcards(note_id,deck_id,template,front_html,back_html,content_hash,uid,position) "
            "VALUES(?,?,'basic',?,?,?,?,1)",
            (note, global_deck, "全局候选题干", "全局答案", "global-hash", "global-uid"))
        hidden_deck = db.execute(
            "INSERT INTO flashcard_decks(scope,name,subject,course_id,status) "
            "VALUES('system','未选课程卡组','物理',11,'published')").lastrowid
        note = db.execute(
            "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source) "
            "VALUES(?,?,?,?, 'system')",
            (hidden_deck, "全局候选题干", "未选课程答案", "家庭电路")).lastrowid
        db.execute(
            "INSERT INTO flashcards(note_id,deck_id,template,front_html,back_html,content_hash,uid,position) "
            "VALUES(?,?,'basic',?,?,?,?,1)",
            (note, hidden_deck, "全局候选题干", "未选课程答案", "hidden-hash", "hidden-uid"))
        db.commit()
        matches = card_suggestions.match_system_cards(
            db, 3, "物理", ["家庭电路"], "全局候选题干")
    assert len(matches) == 1
    assert matches[0]["deck_name"] == "全局公开卡组"
    assert matches[0]["joined"] is False


def test_generate_card_suggestions_dedups_matches_and_validates_payload(monkeypatch):
    reply = {"cards": [
        {"front": "家庭电路中开关应接在哪一侧？", "back": "火线一侧。", "kind": "knowledge"},
        {"front": "开关为什么必须接火线？", "back": "断开后灯具不带电。", "tags": "家庭电路,安全用电",
         "kind": "error", "reason": "错因提醒", "confidence": 0.9},
        {"front": "开关为什么必须接火线？", "back": "重复卡。", "kind": "knowledge"},
        {"front": "", "back": "缺正面", "kind": "knowledge"},
    ]}
    monkeypatch.setattr(card_suggestions.llm, "chat",
                        lambda *args, **kwargs: (json.dumps(reply), "stop", ""))
    cards, error = card_suggestions.generate_card_suggestions(
        {"stem": "家庭电路中开关应接在哪一侧？", "tags": ["家庭电路"], "subject": "物理",
         "answer": "火线", "solution": "开关控制火线"},
        {"student_answer": "零线", "error_reason": "记反了"},
        [{"front": "家庭电路中开关应接在哪一侧？", "back": "火线一侧。"}],
        "https://offline.example/v1", "key", "model")
    assert error == ""
    assert len(cards) == 1
    assert cards[0]["front"] == "开关为什么必须接火线？"
    assert cards[0]["tags"] == "家庭电路 安全用电"
    assert cards[0]["kind"] == "error" and cards[0]["confidence"] == 0.9


def test_judge_system_card_matches_accepts_only_candidate_ids(monkeypatch):
    candidate = {"card_id": 22, "deck_id": 4, "course_id": None, "joined": False,
                 "front": "开关应接火线", "back": "确保断开后灯具不带电", "tags": "家庭电路",
                 "deck_name": "全局卡组"}
    monkeypatch.setattr(
        card_suggestions.llm, "chat",
        lambda *args, **kwargs: (json.dumps({
            "matches": [{"card_id": 22, "coverage": "partial", "confidence": 0.91,
                         "reason": "覆盖接线位置，未覆盖错因提醒"}],
            "uncovered_points": ["开关断开后灯具状态"],
        }), "stop", ""))
    matches, gaps, error = card_suggestions.judge_system_card_matches(
        {"subject": "物理", "stem": "开关为什么接火线", "tags": ["家庭电路"]},
        {"student_answer": "零线", "error_reason": "记反了"}, [candidate],
        "https://offline.example/v1", "key", "model")
    assert error == ""
    assert matches[0]["card_id"] == 22 and matches[0]["ai_confirmed"] is False
    assert gaps == ["开关断开后灯具状态"]

    monkeypatch.setattr(
        card_suggestions.llm, "chat",
        lambda *args, **kwargs: (json.dumps({
            "matches": [{"card_id": 999, "coverage": "full", "confidence": 1,
                         "reason": "伪造 ID"}], "uncovered_points": []}), "stop", ""))
    matches, gaps, error = card_suggestions.judge_system_card_matches(
        {"subject": "物理", "stem": "题干"}, {}, [candidate],
        "https://offline.example/v1", "key", "model")
    assert matches == [] and gaps == [] and "无效" in error


def test_card_suggestion_endpoint_requires_answer(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        question_id = _manual_question(db)
        db.commit()
    response = client_for(3).post(
        f"/student/wrong-question/manual/{question_id}/card-suggestions", json={},
        headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 400
    assert response.json["need_answer"] is True


def test_card_suggestion_without_ai_only_returns_labeled_local_matches(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        question_id = _manual_question(db)
        _answer_note(db, question_id)
        _system_card(db)
        db.commit()
    with mock.patch.object(a, "_student_manual_ai_teacher",
                           return_value=(0, ("", "", ""), "AI 尚未配置")), \
            mock.patch.object(a.card_suggestions, "judge_system_card_matches") as judge:
        response = client_for(3).post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions", json={},
            headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200
    assert response.json["local_only"] is True
    assert response.json["matches"]
    assert "未做 AI 语义判重" in response.json["notice"]
    assert "stage_token" not in response.json
    judge.assert_not_called()


def test_card_suggestion_endpoint_skips_complex_geometry(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        question_id = _manual_question(db, subject="数学", stem="求证三角形全等")
        _answer_note(db, question_id, figure_complexity="complex", answer="不会")
        db.commit()
    with mock.patch.object(a, "_student_manual_ai_teacher") as teacher, \
            mock.patch.object(a.card_suggestions, "judge_system_card_matches") as judge:
        response = client_for(3).post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions", json={},
            headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 200
    assert response.json["ok"] is True and "cards" not in response.json
    assert "图形较复杂" in response.json["notice"]
    teacher.assert_not_called()
    judge.assert_not_called()


def test_card_suggestion_endpoint_and_adopt_flow(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        question_id = _manual_question(db)
        _answer_note(db, question_id)
        system_card_id = _system_card(db)
        db.commit()
    cards = [{"front": "开关为什么必须接火线？", "back": "断开后灯具不带电。",
              "tags": "家庭电路 安全用电", "kind": "error", "reason": "错因提醒", "confidence": 0.9}]
    classified = [{"card_id": system_card_id, "deck_id": 1, "course_id": 10, "joined": True,
                   "front": "家庭电路中开关应接在哪一侧？", "back": "火线一侧。",
                   "tags": "家庭电路 安全用电", "deck_name": "家庭电路系统卡组",
                   "ai_coverage": "partial", "ai_confidence": 0.92,
                   "ai_reason": "只覆盖接线位置，未覆盖断电安全提醒。",
                   "ai_confirmed": False}]
    with mock.patch.object(a, "_student_manual_ai_teacher",
                           return_value=(2, ("https://offline.example/v1", "secret", "model"), "")), \
            mock.patch.object(a.card_suggestions, "judge_system_card_matches",
                              return_value=(classified, ["断开开关后灯具是否仍带电"], "")) as judge, \
            mock.patch.object(a.card_suggestions, "generate_card_suggestions",
                              return_value=(cards, "")) as generate:
        client = client_for(3)
        response = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions", json={},
            headers={"X-CSRF-Token": "regression-token"})
        assert response.status_code == 200, response.get_data(as_text=True)
        body = response.json
        assert body["matches"] and body["matches"][0]["ai_coverage"] == "partial"
        assert body["uncovered_points"] == ["断开开关后灯具是否仍带电"]
        assert body["fully_covered"] is False
        assert "cards" not in body
        judge.assert_called_once()
        generate.assert_not_called()

        generated = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions/generate",
            json={"stage_token": body["stage_token"]},
            headers={"X-CSRF-Token": "regression-token"})
        assert generated.status_code == 200, generated.get_data(as_text=True)
        assert generated.json["cards"] == cards
        generate.assert_called_once()
        replay = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions/generate",
            json={"stage_token": body["stage_token"]},
            headers={"X-CSRF-Token": "regression-token"})
        assert replay.status_code == 409
        assert generate.call_count == 1

        adopted = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions/adopt",
            json={"deck_id": 0, "front": cards[0]["front"], "back": cards[0]["back"],
                  "tags": cards[0]["tags"]},
            headers={"X-CSRF-Token": "regression-token"})
        assert adopted.status_code == 200, adopted.get_data(as_text=True)
        assert adopted.json["duplicate"] is False and adopted.json["deck_name"] == "错题卡片"
        again = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions/adopt",
            json={"deck_id": adopted.json["deck_id"], "front": cards[0]["front"],
                  "back": cards[0]["back"]},
            headers={"X-CSRF-Token": "regression-token"})
        assert again.json["duplicate"] is True

        system_adopt = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions/adopt",
            json={"deck_id": adopted.json["deck_id"],
                  "system_card_id": body["matches"][0]["card_id"]},
            headers={"X-CSRF-Token": "regression-token"})
        assert system_adopt.status_code == 200
        assert system_adopt.json["duplicate"] is False

    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute(
            "SELECT COUNT(*) FROM student_card_suggestion_requests "
            "WHERE student_id=3 AND source_type='manual' AND record_id=?",
            (question_id,)).fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM flashcards c JOIN flashcard_decks d ON d.id=c.deck_id "
            "WHERE d.scope='personal' AND d.owner_id=3").fetchone()[0] == 2


def test_card_suggestion_stage_is_session_bound_and_question_fingerprint_checked(
        teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        question_id = _manual_question(db)
        _answer_note(db, question_id)
        db.commit()
    card = {"front": "开关接火线？", "back": "是。", "tags": "家庭电路",
            "kind": "knowledge", "confidence": 0.8}
    with mock.patch.object(a, "_student_manual_ai_teacher",
                           return_value=(2, ("https://offline.example/v1", "secret", "model"), "")), \
            mock.patch.object(a.card_suggestions, "judge_system_card_matches",
                              return_value=([], ["开关的安全接线原则"], "")), \
            mock.patch.object(a.card_suggestions, "generate_card_suggestions",
                              return_value=([card], "")) as generate:
        client = client_for(3)
        first = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions", json={},
            headers={"X-CSRF-Token": "regression-token"})
        assert first.status_code == 200
        token = first.json["stage_token"]

        other_session = client_for(3)
        denied = other_session.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions/generate",
            json={"stage_token": token}, headers={"X-CSRF-Token": "regression-token"})
        assert denied.status_code == 409
        generate.assert_not_called()

        with teaching_app.app_context():
            db = a.get_db()
            db.execute(
                "UPDATE student_wrong_question_notes SET error_reason='后来修改的错因' "
                "WHERE student_id=3 AND source_type='manual' AND source_key=?",
                (f"manual:{question_id}",))
            db.commit()
        stale = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions/generate",
            json={"stage_token": token}, headers={"X-CSRF-Token": "regression-token"})
        assert stale.status_code == 409
        assert "已变化" in stale.json["error"]
        generate.assert_not_called()


def test_card_suggestion_full_coverage_skips_generation(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        question_id = _manual_question(db)
        _answer_note(db, question_id)
        system_card_id = _system_card(db)
        db.commit()
    full_match = [{"card_id": system_card_id, "ai_coverage": "full",
                   "ai_confidence": 0.98, "ai_reason": "完整覆盖该考点与错因。",
                   "ai_confirmed": True}]
    with mock.patch.object(a, "_student_manual_ai_teacher",
                           return_value=(2, ("https://offline.example/v1", "secret", "model"), "")), \
            mock.patch.object(a.card_suggestions, "judge_system_card_matches",
                              return_value=(full_match, [], "")), \
            mock.patch.object(a.card_suggestions, "generate_card_suggestions") as generate:
        client = client_for(3)
        response = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions", json={},
            headers={"X-CSRF-Token": "regression-token"})
        assert response.status_code == 200
        assert response.json["fully_covered"] is True
        blocked = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions/generate",
            json={"stage_token": response.json["stage_token"]},
            headers={"X-CSRF-Token": "regression-token"})
        assert blocked.status_code == 409
        generate.assert_not_called()


def test_card_suggestion_stage_rejects_changed_system_candidate(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        question_id = _manual_question(db)
        _answer_note(db, question_id)
        system_card_id = _system_card(db)
        db.commit()
    partial_match = [{"card_id": system_card_id, "ai_coverage": "partial",
                      "ai_confidence": 0.9, "ai_reason": "部分覆盖。",
                      "ai_confirmed": False}]
    with mock.patch.object(a, "_student_manual_ai_teacher",
                           return_value=(2, ("https://offline.example/v1", "secret", "model"), "")), \
            mock.patch.object(a.card_suggestions, "judge_system_card_matches",
                              return_value=(partial_match, ["未覆盖错因"], "")), \
            mock.patch.object(a.card_suggestions, "generate_card_suggestions") as generate:
        client = client_for(3)
        response = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions", json={},
            headers={"X-CSRF-Token": "regression-token"})
        assert response.status_code == 200
        with teaching_app.app_context():
            db = a.get_db()
            db.execute("UPDATE flashcards SET back_html='系统卡已修订' WHERE id=?",
                       (system_card_id,))
            db.commit()
        stale = client.post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions/generate",
            json={"stage_token": response.json["stage_token"]},
            headers={"X-CSRF-Token": "regression-token"})
        assert stale.status_code == 409
        assert "系统卡已更新" in stale.json["error"]
        generate.assert_not_called()


def test_card_suggestion_endpoint_rate_limit_blocks_ai(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        question_id = _manual_question(db)
        _answer_note(db, question_id)
        db.executemany(
            "INSERT INTO student_card_suggestion_requests(student_id,source_type,record_id,created_at) "
            "VALUES(3,'manual',?,CURRENT_TIMESTAMP)", [(question_id,)] * 3)
        db.commit()
    with mock.patch.object(a, "_student_manual_ai_teacher",
                           return_value=(2, ("https://offline.example/v1", "secret", "model"), "")), \
            mock.patch.object(a.card_suggestions, "judge_system_card_matches") as judge:
        response = client_for(3).post(
            f"/student/wrong-question/manual/{question_id}/card-suggestions", json={},
            headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 429
    judge.assert_not_called()


def test_adopt_rejects_other_students_personal_deck(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        question_id = _manual_question(db)
        _answer_note(db, question_id)
        foreign = db.execute(
            "INSERT INTO flashcard_decks(scope,owner_id,name,status) "
            "VALUES('personal',4,'别人的卡组','published')").lastrowid
        db.commit()
    response = client_for(3).post(
        f"/student/wrong-question/manual/{question_id}/card-suggestions/adopt",
        json={"deck_id": foreign, "front": "正面", "back": "背面"},
        headers={"X-CSRF-Token": "regression-token"})
    assert response.status_code == 403
