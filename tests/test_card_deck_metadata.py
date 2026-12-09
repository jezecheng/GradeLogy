"""System/public deck master-data edits use isolated synthetic teaching data."""
import sqlite3

import pytest

import app as a
from utilities import anki
from utilities.card_library_migration import migrate_public_anki_to_flashcards
from tests.test_anki_pipeline import import_deck, payload, preview, commit


CSRF = {"_csrf": "regression-token"}


@pytest.fixture
def system_deck(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE users SET must_change_password=0 WHERE id=1")
        deck_id = db.execute(
            "INSERT INTO flashcard_decks(scope,name,description,subject,stage,status,created_by) "
            "VALUES('system','合成系统组','原说明','物理','初中','published',2)"
        ).lastrowid
        a._store_import_cards(db, deck_id, [{"front": "合成问题", "back": "合成答案", "tags": "合成"}], source="system")
        card_id = db.execute("SELECT id FROM flashcards WHERE deck_id=?", (deck_id,)).fetchone()[0]
        db.execute("INSERT INTO student_deck_subscriptions(student_id,deck_id) VALUES(3,?)", (deck_id,))
        db.execute("INSERT INTO student_flashcard_states(student_id,card_id,state,reps,interval_days) "
                   "VALUES(3,?,'review',5,7)", (card_id,))
        db.execute("INSERT INTO student_flashcard_reviews(card_id,student_id,rating,reviewed_at) "
                   "VALUES(?,3,'good',12345)", (card_id,))
        db.commit()
    return deck_id


def _row(application, table, row_id):
    with application.app_context():
        return dict(a.get_db().execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone())


def _learning_snapshot(application):
    with application.app_context():
        return {table: [dict(row) for row in a.get_db().execute(f"SELECT * FROM {table}")]
                for table in ("flashcards", "flashcard_notes", "student_deck_subscriptions",
                              "student_flashcard_states", "student_flashcard_reviews")}


@pytest.mark.parametrize("user_id", [1, 2])
def test_teacher_and_admin_can_edit_all_business_fields_without_resetting_learning(
        teaching_app, client_for, system_deck, user_id):
    client = client_for(user_id)
    original = _row(teaching_app, "flashcard_decks", system_deck)
    before = _learning_snapshot(teaching_app)
    page = client.get(f"/admin/flashcards?deck={system_deck}")
    assert page.status_code == 200
    assert 'id="deck-metadata"' in page.get_data(as_text=True)
    if user_id == 2:
        assert "创建草稿卡组" not in page.get_data(as_text=True)
    if user_id == 1:
        assert "JSON / TSV 丰富导入" in page.get_data(as_text=True)
        assert f"/anki/import?target_flashcard_deck_id={system_deck}" in page.get_data(as_text=True)
    fields = {"name": "新名称" * 20, "description": "新说明", "subject": "历史", "stage": "高中",
              "grade_term": "六至九年级", "chapter_path": "中国历史::专题", "course_id": "10",
              "ai_provider": "google", "ai_model": "Gemini synthetic"}
    response = client.post(f"/admin/flashcards/decks/{system_deck}/update", data={
        **CSRF, "version": str(original["version"]), **fields,
        "scope": "personal", "owner_id": "5", "status": "archived", "source_anki_deck_id": "999",
    })
    assert response.status_code == 302
    edited = _row(teaching_app, "flashcard_decks", system_deck)
    for key, value in fields.items():
        assert edited[key] == (10 if key == "course_id" else value)
    assert edited["version"] == original["version"] + 1
    for key in ("scope", "owner_id", "status", "created_by", "source_anki_deck_id", "created_at"):
        assert edited[key] == original[key]
    assert _learning_snapshot(teaching_app) == before
    assert fields["name"] in client_for(3).get("/student/cards").get_data(as_text=True)
    assert fields["name"] not in client_for(5).get("/student/cards").get_data(as_text=True)


@pytest.mark.parametrize("invalid", [
    {"name": " "}, {"name": "x" * 201}, {"description": "x" * 201}, {"subject": "x" * 41},
    {"stage": "unknown-stage"}, {"grade_term": "x" * 81}, {"chapter_path": "x" * 501},
    {"course_id": "invalid"}, {"course_id": "0"}, {"course_id": "999"},
    {"ai_model": "x" * 161}, {"name": "bad\x00name"},
])
def test_invalid_metadata_is_rejected_atomically(teaching_app, client_for, system_deck, invalid):
    original = _row(teaching_app, "flashcard_decks", system_deck)
    response = client_for(2).post(f"/admin/flashcards/decks/{system_deck}/update", data={
        **CSRF, "version": str(original["version"]), "name": "不能部分保存的新名称", **invalid,
    })
    assert response.status_code == 400
    assert _row(teaching_app, "flashcard_decks", system_deck) == original


def test_student_cannot_edit_or_open_system_master_data(teaching_app, client_for, system_deck):
    student = client_for(3)
    assert student.get(f"/admin/flashcards?deck={system_deck}").status_code == 403
    assert student.post(f"/admin/flashcards/decks/{system_deck}/update", data={
        **CSRF, "version": "1", "name": "越权名称",
    }).status_code == 403
    teacher = client_for(2)
    assert teacher.post(f"/admin/flashcards/decks/{system_deck}/update", data={
        "version": "1", "name": "缺少CSRF",
    }).status_code == 302
    assert teacher.post(f"/admin/flashcards/decks/{system_deck}/update", json={
        "version": 1, "name": "禁止JSON写入",
    }, headers={"X-CSRF-Token": "regression-token"}).status_code == 415
    assert _row(teaching_app, "flashcard_decks", system_deck)["name"] == "合成系统组"


def test_stale_version_duplicate_name_and_personal_deck_are_rejected(teaching_app, client_for, system_deck):
    teacher = client_for(2)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO flashcard_decks(scope,name) VALUES('system','已有名称')")
        personal_id = db.execute("INSERT INTO flashcard_decks(scope,owner_id,name) "
                                 "VALUES('personal',3,'学生私人组')").lastrowid
        db.commit()
    url = f"/admin/flashcards/decks/{system_deck}/update"
    assert teacher.post(url, data={**CSRF, "version": "1", "name": "已有名称"}).status_code == 400
    assert teacher.post(url, data={**CSRF, "version": "1", "name": "第一位教师改名"}).status_code == 302
    assert teacher.post(url, data={**CSRF, "version": "1", "name": "过期编辑"}).status_code == 409
    assert teacher.post(url, data={**CSRF, "name": "无版本"}).status_code == 400
    assert teacher.post(f"/admin/flashcards/decks/{personal_id}/update", data={
        **CSRF, "version": "1", "name": "不许改学生私人组",
    }).status_code == 404
    assert teacher.get(f"/admin/flashcards?deck={personal_id}").status_code == 404


def _public_source(teaching_app, client_for):
    teacher = client_for(2)
    import_deck(teacher, payload(title="合成公共历史组", subject="历史"))
    with teaching_app.app_context():
        db = a.get_db()
        source_id = db.execute("SELECT id FROM anki_decks").fetchone()[0]
        migrate_public_anki_to_flashcards(db)
        db.commit()
        canonical_id = db.execute("SELECT id FROM flashcard_decks WHERE source_anki_deck_id=?", (source_id,)).fetchone()[0]
    return teacher, source_id, canonical_id


@pytest.mark.parametrize("user_id", [1, 2])
def test_public_master_data_edit_syncs_to_system_catalog(teaching_app, client_for, route_url, user_id):
    _, source_id, canonical_id = _public_source(teaching_app, client_for)
    original = _row(teaching_app, "anki_decks", source_id)
    before = _learning_snapshot(teaching_app)
    page = client_for(user_id).get(route_url("anki.detail", deck_id=source_id))
    assert page.status_code == 200
    assert "编辑牌组主数据" in page.get_data(as_text=True)
    url = route_url("anki.update_deck", deck_id=source_id)
    response = client_for(user_id).post(url, data={
        **CSRF, "version": anki.deck_version(original), "title": "新公共名称", "subject": "历史",
        "grade_term": "九年级", "chapter_path": "新章节", "ai_provider": "deepseek", "ai_model": "DeepSeek synthetic",
    })
    assert response.status_code == 302
    source = _row(teaching_app, "anki_decks", source_id)
    canonical = _row(teaching_app, "flashcard_decks", canonical_id)
    assert source["title"] == canonical["name"] == "新公共名称"
    for key in ("subject", "grade_term", "chapter_path", "ai_provider", "ai_model"):
        assert source[key] == canonical[key]
    assert _learning_snapshot(teaching_app) == before
    assert client_for(user_id).post(url, data={
        **CSRF, "version": anki.deck_version(original), "title": "过期编辑",
    }).status_code == 409
    assert client_for(3).post(url, data={**CSRF, "version": anki.deck_version(source), "title": "越权编辑"}).status_code == 403


def test_system_edit_syncs_public_source_and_survives_later_import(teaching_app, client_for, route_url):
    teacher, source_id, canonical_id = _public_source(teaching_app, client_for)
    before = _learning_snapshot(teaching_app)
    source_before = _row(teaching_app, "anki_decks", source_id)
    token, _ = preview(teacher, payload(), target_deck_id=str(source_id))
    response = teacher.post(f"/admin/flashcards/decks/{canonical_id}/update", data={
        **CSRF, "version": "1", "name": "系统入口修改的公共名称", "description": "补充说明",
        "stage": "初中", "grade_term": "九年级", "course_id": "10", "ai_provider": "google", "ai_model": "Gemini updated",
    })
    assert response.status_code == 302
    assert _learning_snapshot(teaching_app) == before
    assert _row(teaching_app, "anki_decks", source_id)["title"] == "系统入口修改的公共名称"
    assert commit(teacher, token, ["skip"]).status_code == 409  # old import snapshot was invalidated
    assert teacher.post(route_url("anki.update_deck", deck_id=source_id), data={
        **CSRF, "version": anki.deck_version(source_before), "title": "旧页面改名",
    }).status_code == 409
    fresh, _ = preview(teacher, payload(), target_deck_id=str(source_id))
    assert commit(teacher, fresh, ["skip"]).status_code == 302
    with teaching_app.app_context():
        db = a.get_db()
        migrate_public_anki_to_flashcards(db, source_deck_ids=[source_id])
        db.commit()
    canonical = _row(teaching_app, "flashcard_decks", canonical_id)
    assert canonical["name"] == "系统入口修改的公共名称"
    assert (canonical["description"], canonical["stage"], canonical["course_id"]) == ("补充说明", "初中", 10)

    # Legacy Anki URLs must not bypass the newly edited course visibility.
    outsider = client_for(5)
    outsider_legacy = outsider.get("/anki")
    assert outsider_legacy.status_code == 302
    assert canonical["name"] not in outsider.get(outsider_legacy.headers["Location"]).get_data(as_text=True)
    assert outsider.get(route_url("anki.study", deck_id=source_id)).status_code == 404
    assert outsider.get(route_url("anki.export", deck_id=source_id, format="tsv")).status_code == 404
    assert outsider.post(route_url("anki.subscription", deck_id=source_id), data={**CSRF, "action": "subscribe"}).status_code == 404
    student_legacy = client_for(3).get("/anki")
    assert student_legacy.status_code == 302
    assert canonical["name"] in client_for(3).get(student_legacy.headers["Location"]).get_data(as_text=True)


def test_cutover_uses_unified_card_catalog_with_anki_tools_as_compatibility_links(
        teaching_app, client_for, route_url):
    _, source_id, canonical_id = _public_source(teaching_app, client_for)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute(
            "UPDATE anki_cards SET card_type='dimension_list',chapter_path='专题::核心维度',"
            "keywords_json='[\"三权分立\"]',easy_mistake_tip='区分制度与原则',"
            "ai_provider='google',ai_model='Gemini' WHERE deck_id=?",
            (source_id,))
        migrate_public_anki_to_flashcards(db, source_deck_ids=[source_id])
        db.commit()
    teacher = client_for(2)
    legacy = teacher.get("/anki")
    assert legacy.status_code == 302 and legacy.headers["Location"].startswith("/admin/flashcards")
    page = teacher.get(f"/admin/flashcards?deck={canonical_id}")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "公共 Anki 功能（已并入此卡组）" in html
    assert f"/anki/import?target_deck_id={source_id}" in html
    assert route_url("anki.detail", deck_id=source_id) in html
    assert route_url("anki.export", deck_id=source_id, format="apkg") in html
    assert "公共 Anki 卡片库" not in html
    assert "维度清单" in html and "专题::核心维度" in html
    assert "三权分立" in html and "区分制度与原则" in html
    assert "Google" in html and "Gemini" in html

    student = client_for(3)
    student_page = student.get("/student/cards").get_data(as_text=True)
    assert "公共 Anki 卡片库" not in student_page
    old_student_index = student.get("/anki")
    assert old_student_index.status_code == 302
    assert old_student_index.headers["Location"].startswith("/student/cards")


@pytest.mark.parametrize("entry", ["system", "public"])
def test_archived_source_deck_stays_archived_after_metadata_edit(teaching_app, client_for, route_url, entry):
    teacher, source_id, canonical_id = _public_source(teaching_app, client_for)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE flashcard_decks SET status='archived' WHERE id=?", (canonical_id,))
        db.commit()
    if entry == "system":
        url = f"/admin/flashcards/decks/{canonical_id}/update"
        fields = {"version": "1", "name": "已下架组新名称"}
    else:
        url = route_url("anki.update_deck", deck_id=source_id)
        fields = {"version": anki.deck_version(_row(teaching_app, "anki_decks", source_id)),
                  "title": "已下架组新名称"}
    assert teacher.post(url, data={**CSRF, **fields}).status_code == 302
    assert _row(teaching_app, "flashcard_decks", canonical_id)["status"] == "archived"
    assert _row(teaching_app, "anki_decks", source_id)["is_published"] == 0


def test_metadata_sync_rolls_back_source_when_canonical_update_fails(teaching_app, client_for):
    teacher, source_id, canonical_id = _public_source(teaching_app, client_for)
    source = _row(teaching_app, "anki_decks", source_id)
    canonical = _row(teaching_app, "flashcard_decks", canonical_id)
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("CREATE TRIGGER fail_deck_metadata BEFORE UPDATE ON flashcard_decks "
                   "BEGIN SELECT RAISE(ABORT,'synthetic metadata failure'); END")
        db.commit()
    with pytest.raises(sqlite3.IntegrityError):
        teacher.post(f"/admin/flashcards/decks/{canonical_id}/update", data={
            **CSRF, "version": "1", "name": "不能部分保存",
        })
    assert _row(teaching_app, "anki_decks", source_id) == source
    assert _row(teaching_app, "flashcard_decks", canonical_id) == canonical
