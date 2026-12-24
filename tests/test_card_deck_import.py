"""Rich system-card imports target the canonical catalog using synthetic data only."""
import json
import re

import app as a
from tests.test_anki_pipeline import import_deck, payload as anki_payload
from utilities.card_library_migration import migrate_public_anki_to_flashcards


CSRF = {"_csrf": "regression-token"}


def _deck(db, *, name="统一导入合成卡组"):
    return db.execute(
        "INSERT INTO flashcard_decks(scope,name,subject,grade_term,status) "
        "VALUES('system',?,'道德与法治','八年级下册','published')", (name,)
    ).lastrowid


def _payload(front="宪法原则是什么？", back="国家的一切权力属于人民。"):
    return {
        "title": "由目标卡组覆盖",
        "subject": "道德与法治",
        "grade_term": "八年级下册",
        "cards": [{
            "card_type": "dimension_list",
            "chapter_path": "第一单元::宪法",
            "front": front,
            "answer_points": [back, "第二个答案要点"],
            "keywords": ["宪法原则", "人民"],
            "easy_mistake_tip": "区分国家性质与根本制度",
            "tags": "宪法 道法",
            "ai_provider": "google",
            "ai_model": "Gemini synthetic",
        }],
    }


def _preview(client, deck_id, payload):
    response = client.post("/anki/preview", data={
        **CSRF,
        "target_flashcard_deck_id": str(deck_id),
        "content": json.dumps(payload, ensure_ascii=False),
    })
    assert response.status_code == 200, response.get_data(as_text=True)
    token = re.search(r'name="token" value="([a-f0-9]{64})"',
                      response.get_data(as_text=True)).group(1)
    return token, response


def _commit(client, token, deck_id, action="insert", target_ref=""):
    data = {
        **CSRF, "token": token, "confirmed": "1", "card_count": "1",
        "card_0_action": action,
    }
    if target_ref:
        data["card_0_target_card_id"] = target_ref
    return client.post("/anki/commit", data=data)


def test_native_system_deck_rich_import_keeps_anki_metadata_in_canonical_catalog(
        teaching_app, client_for):
    with teaching_app.app_context():
        deck_id = _deck(a.get_db())
        a.get_db().commit()
    admin = client_for(1)
    landing = admin.get(f"/anki/import?target_flashcard_deck_id={deck_id}")
    assert landing.status_code == 200
    assert "统一卡组导入" in landing.get_data(as_text=True)

    token, preview = _preview(admin, deck_id, _payload())
    assert "维度清单" in preview.get_data(as_text=True)
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM flashcards WHERE deck_id=?", (deck_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM anki_decks").fetchone()[0] == 0

    result = _commit(admin, token, deck_id)
    assert result.status_code == 302 and f"deck={deck_id}" in result.headers["Location"]
    with teaching_app.app_context():
        db = a.get_db()
        card = db.execute(
            "SELECT c.*,n.tags FROM flashcards c JOIN flashcard_notes n ON n.id=c.note_id "
            "WHERE c.deck_id=?", (deck_id,)).fetchone()
        assert card["card_type"] == "dimension_list"
        assert card["chapter_path"] == "第一单元::宪法"
        assert json.loads(card["keywords_json"]) == ["宪法原则", "人民"]
        assert card["easy_mistake_tip"] == "区分国家性质与根本制度"
        assert card["ai_provider"] == "google" and card["ai_model"] == "Gemini synthetic"
        assert card["tags"] == "宪法 道法"
        assert db.execute("SELECT COUNT(*) FROM anki_cards").fetchone()[0] == 0


def test_native_import_cross_catalog_duplicate_can_overwrite_without_resetting_progress(
        teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        target_deck = _deck(db, name="目标系统卡组")
        existing_deck = _deck(db, name="另一个系统卡组")
        a._store_import_cards(db, existing_deck, [{
            "front": "宪法原则是什么？", "back": "旧答案。", "tags": "宪法",
        }], source="system")
        existing = db.execute(
            "SELECT id,uid,note_id FROM flashcards WHERE deck_id=?", (existing_deck,)
        ).fetchone()
        db.execute(
            "INSERT INTO student_flashcard_states(student_id,card_id,state,reps,interval_days) "
            "VALUES(3,?,'review',7,11)", (existing["id"],))
        db.execute(
            "INSERT INTO student_flashcard_reviews(card_id,student_id,rating,reviewed_at) "
            "VALUES(?,3,'good',1234)", (existing["id"],))
        db.commit()
        before_reviews = db.execute(
            "SELECT * FROM student_flashcard_reviews WHERE card_id=?", (existing["id"],)
        ).fetchall()

    admin = client_for(1)
    token, page = _preview(admin, target_deck, _payload(back="更新后的答案。"))
    assert "现有匹配卡片" in page.get_data(as_text=True)
    assert f'value="flashcard:{existing["id"]}"' in page.get_data(as_text=True)
    result = _commit(admin, token, target_deck, "overwrite", f"flashcard:{existing['id']}")
    assert result.status_code == 302, result.get_data(as_text=True)

    with teaching_app.app_context():
        db = a.get_db()
        updated = db.execute(
            "SELECT c.*,n.front_html AS note_front,n.back_html AS note_back,n.tags "
            "FROM flashcards c JOIN flashcard_notes n ON n.id=c.note_id WHERE c.id=?",
            (existing["id"],),
        ).fetchone()
        assert updated["id"] == existing["id"] and updated["uid"] == existing["uid"]
        assert updated["note_id"] == existing["note_id"]
        assert updated["note_back"] == "<ol><li>更新后的答案。</li><li>第二个答案要点</li></ol>"
        state = db.execute(
            "SELECT reps,interval_days FROM student_flashcard_states WHERE student_id=3 AND card_id=?",
            (existing["id"],),
        ).fetchone()
        assert tuple(state) == (7, 11)
        after_reviews = db.execute(
            "SELECT * FROM student_flashcard_reviews WHERE card_id=?", (existing["id"],)
        ).fetchall()
        assert [tuple(row) for row in after_reviews] == [tuple(row) for row in before_reviews]
        assert db.execute("SELECT COUNT(*) FROM flashcards WHERE deck_id=?", (target_deck,)).fetchone()[0] == 0


def test_native_rich_import_allows_teacher_and_stale_duplicates_require_repreview(
        teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        deck_id = _deck(db)
        db.commit()
    teacher = client_for(2)
    assert teacher.get(f"/anki/import?target_flashcard_deck_id={deck_id}").status_code == 200
    token, _ = _preview(teacher, deck_id, _payload())
    assert len(token) == 64

    admin = client_for(1)
    token, _ = _preview(admin, deck_id, _payload())
    with teaching_app.app_context():
        db = a.get_db()
        other_deck = _deck(db, name="预览后新增重复项")
        a._store_import_cards(db, other_deck, [{
            "front": "宪法原则是什么？", "back": "并发加入的答案", "tags": "宪法",
        }], source="system")
        db.commit()
    conflict = _commit(admin, token, deck_id, action="insert")
    assert conflict.status_code == 409
    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT COUNT(*) FROM flashcards WHERE deck_id=?", (deck_id,)
        ).fetchone()[0] == 0


def test_teacher_can_create_publish_and_archive_system_deck(teaching_app, client_for):
    teacher = client_for(2)
    response = teacher.post("/admin/flashcards/decks", data={
        **CSRF, "name": "教师自建合成卡组", "subject": "道德与法治", "stage": "高中",
    })
    assert response.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        deck = db.execute(
            "SELECT * FROM flashcard_decks WHERE name=?", ("教师自建合成卡组",)).fetchone()
        assert deck and deck["status"] == "draft"
        deck_id = deck["id"]

    token, _ = _preview(teacher, deck_id, _payload())
    assert _commit(teacher, token, deck_id).status_code == 302
    assert teacher.post(f"/admin/flashcards/decks/{deck_id}/publish", data=CSRF).status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute(
            "SELECT status FROM flashcard_decks WHERE id=?", (deck_id,)).fetchone()[0] == "published"
        assert db.execute(
            "SELECT COUNT(*) FROM flashcards WHERE deck_id=?", (deck_id,)).fetchone()[0] == 1

    assert teacher.post(f"/admin/flashcards/decks/{deck_id}/archive", data=CSRF).status_code == 302
    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT status FROM flashcard_decks WHERE id=?", (deck_id,)).fetchone()[0] == "archived"


def test_admin_can_delete_system_deck_with_cards_and_student_progress(
        teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        deck_id = _deck(db, name="待删除合成卡组")
        note_id = db.execute(
            "INSERT INTO flashcard_notes(deck_id,front_html,back_html) VALUES(?,?,?)",
            (deck_id, "问？", "答。")).lastrowid
        card_id = db.execute(
            "INSERT INTO flashcards(note_id,deck_id,front_html,back_html,uid) "
            "VALUES(?,?,?,?,?)",
            (note_id, deck_id, "问？", "答。", "delete-test-card")).lastrowid
        db.execute("INSERT INTO student_deck_subscriptions(student_id,deck_id) VALUES(3,?)",
                   (deck_id,))
        db.execute("INSERT INTO student_flashcard_states(student_id,card_id) VALUES(3,?)",
                   (card_id,))
        db.execute("INSERT INTO student_flashcard_reviews(card_id,student_id,rating,reviewed_at) "
                   "VALUES(?,3,'good',0)", (card_id,))
        db.commit()

    admin = client_for(1)
    response = admin.post(f"/admin/flashcards/decks/{deck_id}/delete", data=CSRF)
    assert response.status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        for table, column in (("flashcard_decks", "id"), ("flashcard_notes", "deck_id"),
                              ("flashcards", "deck_id"), ("student_deck_subscriptions", "deck_id")):
            assert db.execute(f"SELECT COUNT(*) FROM {table} WHERE {column}=?",
                              (deck_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM student_flashcard_states WHERE card_id=?",
                          (card_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM student_flashcard_reviews WHERE card_id=?",
                          (card_id,)).fetchone()[0] == 0


def test_synced_anki_source_deck_is_kept_when_delete_requested(teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        deck_id = db.execute(
            "INSERT INTO flashcard_decks(scope,name,status,source_anki_deck_id) "
            "VALUES('system','来源同步卡组','published',1)").lastrowid
        db.commit()

    admin = client_for(1)
    assert admin.post(f"/admin/flashcards/decks/{deck_id}/delete", data=CSRF).status_code == 302
    with teaching_app.app_context():
        assert a.get_db().execute(
            "SELECT COUNT(*) FROM flashcard_decks WHERE id=?", (deck_id,)).fetchone()[0] == 1


def test_native_import_can_overwrite_anki_match_and_sync_migrated_replica_progress(
        teaching_app, client_for):
    admin = client_for(1)
    teacher = client_for(2)
    import_deck(teacher, anki_payload(cards=[{
        "front": "宪法原则是什么？", "back": "旧来源答案。", "tags": "宪法",
    }]))
    with teaching_app.app_context():
        db = a.get_db()
        source = db.execute("SELECT * FROM anki_cards").fetchone()
        source_deck_id = source["deck_id"]
        migrate_public_anki_to_flashcards(db)
        db.commit()
        canonical = db.execute(
            "SELECT * FROM flashcards WHERE source_anki_card_id=?", (source["id"],)
        ).fetchone()
        canonical_id = canonical["id"]
        canonical_uid = canonical["uid"]
        db.execute(
            "INSERT INTO student_flashcard_states(student_id,card_id,state,reps,interval_days) "
            "VALUES(3,?,'review',4,9)", (canonical_id,))
        target_deck = _deck(db, name="另一统一目标卡组")
        db.commit()

    token, page = _preview(admin, target_deck, _payload(back="由统一导入更新的答案。"))
    assert f'value="anki:{source["id"]}"' in page.get_data(as_text=True)
    result = _commit(admin, token, target_deck, "overwrite", f"anki:{source['id']}")
    assert result.status_code == 302, result.get_data(as_text=True)

    with teaching_app.app_context():
        db = a.get_db()
        source_after = db.execute("SELECT * FROM anki_cards WHERE id=?", (source["id"],)).fetchone()
        canonical_after = db.execute("SELECT * FROM flashcards WHERE id=?", (canonical_id,)).fetchone()
        state = db.execute(
            "SELECT reps,interval_days FROM student_flashcard_states WHERE student_id=3 AND card_id=?",
            (canonical_id,),
        ).fetchone()
        assert source_after["back_html"] == "<ol><li>由统一导入更新的答案。</li><li>第二个答案要点</li></ol>"
        assert canonical_after["back_html"] == source_after["back_html"]
        assert canonical_after["uid"] == canonical_uid
        assert tuple(state) == (4, 9)
        assert db.execute(
            "SELECT COUNT(*) FROM student_anki_progress WHERE card_id=?", (source["id"],)
        ).fetchone()[0] == 0


def test_native_import_repreview_edits_current_batch_and_invalidates_old_token(
        teaching_app, client_for):
    with teaching_app.app_context():
        deck_id = _deck(a.get_db())
        a.get_db().commit()
    admin = client_for(1)
    old_token, _ = _preview(admin, deck_id, _payload())
    refreshed = admin.post("/anki/repreview", data={
        **CSRF, "token": old_token, "card_count": "1", "selection_present": "1",
        "card_0_selected": "1", "card_0_action": "insert",
        "card_0_front_html": "重新查重后的新正面？",
        "card_0_back_html": "重新查重后的答案。",
        "card_0_keywords": "新关键词",
    })
    assert refreshed.status_code == 200, refreshed.get_data(as_text=True)
    new_token = re.search(r'name="token" value="([a-f0-9]{64})"',
                          refreshed.get_data(as_text=True)).group(1)
    assert new_token != old_token
    assert "重新查重后的新正面？" in refreshed.get_data(as_text=True)
    assert _commit(admin, old_token, deck_id).status_code == 409
    assert _commit(admin, new_token, deck_id).status_code == 302
    with teaching_app.app_context():
        row = a.get_db().execute(
            "SELECT c.front_html,c.keywords_json FROM flashcards c WHERE c.deck_id=?",
            (deck_id,),
        ).fetchone()
        assert row["front_html"] == "重新查重后的新正面？"
        assert json.loads(row["keywords_json"]) == ["新关键词"]
