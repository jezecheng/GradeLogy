"""Unified system-card detail keeps card edits, schedules and Anki exports aligned."""
import json
import re

import app as a
from tests.test_anki_pipeline import import_deck, payload
from utilities.card_library_migration import migrate_public_anki_to_flashcards


CSRF = {"_csrf": "regression-token"}


def _native_deck(db, name):
    return db.execute(
        "INSERT INTO flashcard_decks(scope,name,subject,grade_term,status) "
        "VALUES('system',?,'道德与法治','八年级下册','published')", (name,)
    ).lastrowid


def _native_card(db, deck_id, front, back):
    a._store_import_cards(db, deck_id, [{"front": front, "back": back, "tags": "宪法"}], source="system")
    return db.execute("SELECT * FROM flashcards WHERE deck_id=? ORDER BY id DESC LIMIT 1",
                      (deck_id,)).fetchone()


def test_native_card_edit_confirms_cross_deck_similarity_and_preserves_progress(
        teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        deck_id = _native_deck(db, "统一编辑目标组")
        other_deck = _native_deck(db, "统一编辑相似组")
        card = _native_card(db, deck_id, "旧正面？", "旧背面。")
        peer = _native_card(db, other_deck, "人民代表大会制度有哪些核心特征？", "另一张卡的答案。")
        db.execute(
            "UPDATE flashcards SET card_type='concept_location',chapter_path='专题::宪法',"
            "keywords_json='[\"人民代表大会制度\"]',easy_mistake_tip='旧提示',"
            "ai_provider='google',ai_model='Gemini' WHERE id=?", (card["id"],))
        db.execute(
            "INSERT INTO student_flashcard_states(student_id,card_id,state,reps,interval_days) "
            "VALUES(3,?,'review',8,13)", (card["id"],))
        db.execute(
            "INSERT INTO student_flashcard_reviews(card_id,student_id,rating,reviewed_at) "
            "VALUES(?,3,'good',5555)", (card["id"],))
        db.commit()
        state_before = tuple(db.execute(
            "SELECT * FROM student_flashcard_states WHERE student_id=3 AND card_id=?",
            (card["id"],)).fetchone())
        reviews_before = [tuple(row) for row in db.execute(
            "SELECT * FROM student_flashcard_reviews WHERE card_id=?", (card["id"],))]

    admin = client_for(1)
    edit_url = f"/admin/flashcards/cards/{card['id']}/edit"
    edit_page = admin.get(edit_url)
    assert edit_page.status_code == 200
    body = edit_page.get_data(as_text=True)
    version = re.search(r'name="version" value="([a-f0-9]+)"', body).group(1)
    fields = {
        **CSRF, "version": version, "card_type": "dimension_list",
        "front_html": "人民代表大会制度有哪些核心特征？", "back_html": "新背面。",
        "chapter_path": "专题::政治制度", "keywords": "人民代表大会制度，宪法",
        "easy_mistake_tip": "不能与国家性质混淆", "ai_provider": "deepseek",
        "ai_model": "DeepSeek synthetic", "tags": "宪法 制度",
    }
    warning = admin.post(edit_url, data=fields)
    assert warning.status_code == 409
    warning_html = warning.get_data(as_text=True)
    assert "相似卡片确认" in warning_html and "确认仍保存" in warning_html
    snapshot = re.search(r'name="duplicate_snapshot" value="([a-f0-9]+)"',
                         warning_html).group(1)
    saved = admin.post(edit_url, data={**fields, "confirm_duplicates": "1",
                                       "duplicate_snapshot": snapshot})
    assert saved.status_code == 302

    with teaching_app.app_context():
        db = a.get_db()
        updated = db.execute(
            "SELECT c.*,n.tags FROM flashcards c JOIN flashcard_notes n ON n.id=c.note_id "
            "WHERE c.id=?", (card["id"],)).fetchone()
        assert updated["uid"] == card["uid"] and updated["id"] == card["id"]
        assert updated["card_type"] == "dimension_list"
        assert updated["chapter_path"] == "专题::政治制度"
        assert json.loads(updated["keywords_json"]) == ["人民代表大会制度", "宪法"]
        assert updated["easy_mistake_tip"] == "不能与国家性质混淆"
        assert updated["ai_provider"] == "deepseek"
        assert db.execute("SELECT id FROM flashcards WHERE id=?", (peer["id"],)).fetchone()
        state_after = tuple(db.execute(
            "SELECT * FROM student_flashcard_states WHERE student_id=3 AND card_id=?",
            (card["id"],)).fetchone())
        reviews_after = [tuple(row) for row in db.execute(
            "SELECT * FROM student_flashcard_reviews WHERE card_id=?", (card["id"],))]
        assert state_after == state_before
        assert reviews_after == reviews_before


def test_native_system_deck_exports_tsv_and_apkg_through_unified_routes(
        teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        deck_id = _native_deck(db, "统一导出卡组")
        card = _native_card(db, deck_id, "什么是宪法原则？", "国家的一切权力属于人民。")
        db.execute(
            "UPDATE flashcards SET card_type='dimension_list',chapter_path='第一单元::宪法',"
            "keywords_json='[\"宪法原则\"]',easy_mistake_tip='区分国家性质',"
            "ai_provider='google',ai_model='Gemini' WHERE id=?", (card["id"],))
        db.commit()
    client = client_for(2)
    tsv = client.get(f"/admin/flashcards/decks/{deck_id}/export/tsv")
    assert tsv.status_code == 200
    assert b"attachment" in tsv.headers["Content-Disposition"].encode()
    assert "易错提示：区分国家性质" in tsv.get_data(as_text=True)
    assert "Google" in tsv.get_data(as_text=True) and "Gemini" in tsv.get_data(as_text=True)
    apkg = client.get(f"/admin/flashcards/decks/{deck_id}/export/apkg")
    assert apkg.status_code == 200
    assert apkg.data.startswith(b"PK")


def test_anki_origin_card_edit_link_uses_compatibility_editor(teaching_app, client_for, route_url):
    teacher = client_for(2)
    import_deck(teacher, payload())
    with teaching_app.app_context():
        db = a.get_db()
        source = db.execute("SELECT * FROM anki_cards").fetchone()
        migrate_public_anki_to_flashcards(db)
        db.commit()
        canonical = db.execute(
            "SELECT id FROM flashcards WHERE source_anki_card_id=?", (source["id"],)
        ).fetchone()
    response = client_for(1).get(f"/admin/flashcards/cards/{canonical['id']}/edit")
    assert response.status_code == 302
    expected = route_url("anki.detail", deck_id=source["deck_id"]) + f"#card-{source['id']}"
    assert response.headers["Location"] == expected
