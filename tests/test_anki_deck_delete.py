"""Hard-delete public Anki flow is explicit, audited and tested on synthetic data."""
import re

import app as a
from tests.test_anki_pipeline import import_deck, payload, rows
from utilities.card_library_migration import migrate_public_anki_to_flashcards


CSRF = {"_csrf": "regression-token"}


def _delete_url(route_url, deck_id):
    return route_url("anki.delete_deck", deck_id=deck_id)


def test_admin_delete_confirmation_unsubscribes_removes_progress_and_keeps_aggregate_audit(
        teaching_app, client_for, route_url):
    import_deck(client_for(2), payload())
    with teaching_app.app_context():
        db = a.get_db()
        deck = dict(db.execute("SELECT * FROM anki_decks").fetchone())
        card = db.execute("SELECT * FROM anki_cards WHERE deck_id=?", (deck["id"],)).fetchone()
        db.executemany(
            "INSERT INTO student_anki_subscriptions(student_id,deck_id) VALUES(?,?)",
            [(3, deck["id"]), (4, deck["id"])])
        db.execute(
            "INSERT INTO student_anki_progress(student_id,card_id,deck_id,status,review_count) "
            "VALUES(3,?,?,'mastered',5)", (card["id"], deck["id"]))
        db.commit()

    admin = client_for(1)
    teacher = client_for(2)
    url = _delete_url(route_url, deck["id"])
    assert teacher.get(url).status_code == 403
    confirmation = admin.get(url)
    assert confirmation.status_code == 200
    html = confirmation.get_data(as_text=True)
    assert "永久删除公共牌组" in html
    assert "1</strong> 张卡片" in html
    assert "2</strong> 个学生订阅" in html
    assert "1</strong> 条 Anki 学习进度" in html
    snapshot = re.search(r'name="snapshot" value="([a-f0-9]+)"', html).group(1)
    version = re.search(r'name="version" value="([a-f0-9]+)"', html).group(1)
    assert len(rows(teaching_app, "anki_decks")) == 1

    incomplete = admin.post(url, data={**CSRF, "version": version, "snapshot": snapshot,
                                       "confirm_title": deck["title"], "confirm_text": "DELETE"})
    assert incomplete.status_code == 400
    assert len(rows(teaching_app, "anki_cards")) == 1

    deleted = admin.post(url, data={
        **CSRF, "version": version, "snapshot": snapshot,
        "confirm_title": deck["title"], "confirm_text": "DELETE",
        "confirm_unsubscribe": "1", "confirm_progress_loss": "1",
    })
    assert deleted.status_code == 302
    assert rows(teaching_app, "anki_decks") == []
    assert rows(teaching_app, "anki_cards") == []
    assert rows(teaching_app, "student_anki_subscriptions") == []
    assert rows(teaching_app, "student_anki_progress") == []
    audit = rows(teaching_app, "anki_deck_deletion_audit")
    assert len(audit) == 1
    assert (audit[0]["source_deck_id"], audit[0]["card_count"],
            audit[0]["subscriber_count"], audit[0]["progress_count"]) == (
                deck["id"], 1, 2, 1)
    assert "student_id" not in audit[0] and "card contents" not in str(audit[0])


def test_delete_rejects_migrated_source_deck_and_preserves_unified_progress(
        teaching_app, client_for, route_url):
    import_deck(client_for(2), payload())
    with teaching_app.app_context():
        db = a.get_db()
        deck = dict(db.execute("SELECT * FROM anki_decks").fetchone())
        card_id = db.execute("SELECT id FROM anki_cards WHERE deck_id=?", (deck["id"],)).fetchone()[0]
        db.execute("INSERT INTO student_anki_subscriptions(student_id,deck_id) VALUES(3,?)",
                   (deck["id"],))
        db.execute(
            "INSERT INTO student_anki_progress(student_id,card_id,deck_id,status,review_count) "
            "VALUES(3,?,?,'learning',1)", (card_id, deck["id"]))
        db.commit()
        card = db.execute("SELECT * FROM anki_cards WHERE deck_id=?", (deck["id"],)).fetchone()
        migrate_public_anki_to_flashcards(db)
        db.commit()
        canonical = db.execute(
            "SELECT id FROM flashcards WHERE source_anki_card_id=?", (card["id"],)
        ).fetchone()[0]
        db.commit()

    response = client_for(1).get(_delete_url(route_url, deck["id"]))
    assert response.status_code == 409
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute("SELECT COUNT(*) FROM anki_decks WHERE id=?", (deck["id"],)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM anki_cards WHERE deck_id=?", (deck["id"],)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM flashcards WHERE id=?", (canonical,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM student_flashcard_states WHERE card_id=?",
                          (canonical,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM anki_deck_deletion_audit").fetchone()[0] == 0


def test_delete_confirmation_expires_when_subscription_snapshot_changes(
        teaching_app, client_for, route_url):
    import_deck(client_for(2), payload())
    admin = client_for(1)
    with teaching_app.app_context():
        db = a.get_db()
        deck = dict(db.execute("SELECT * FROM anki_decks").fetchone())
        card_id = db.execute("SELECT id FROM anki_cards WHERE deck_id=?", (deck["id"],)).fetchone()[0]
        db.execute("INSERT INTO student_anki_subscriptions(student_id,deck_id) VALUES(3,?)",
                   (deck["id"],))
        db.execute(
            "INSERT INTO student_anki_progress(student_id,card_id,deck_id,status,review_count) "
            "VALUES(3,?,?,'learning',1)", (card_id, deck["id"]))
        db.commit()
    url = _delete_url(route_url, deck["id"])
    confirmation = admin.get(url)
    html = confirmation.get_data(as_text=True)
    snapshot = re.search(r'name="snapshot" value="([a-f0-9]+)"', html).group(1)
    version = re.search(r'name="version" value="([a-f0-9]+)"', html).group(1)
    with teaching_app.app_context():
        a.get_db().execute(
            "UPDATE student_anki_progress SET review_count=2,status='mastered' "
            "WHERE student_id=3 AND card_id=?", (card_id,))
        a.get_db().commit()
    stale = admin.post(url, data={
        **CSRF, "version": version, "snapshot": snapshot,
        "confirm_title": deck["title"], "confirm_text": "DELETE",
        "confirm_unsubscribe": "1", "confirm_progress_loss": "1",
    })
    assert stale.status_code == 409
    assert "发生变化" in stale.get_data(as_text=True)
    assert len(rows(teaching_app, "anki_decks")) == 1
    assert len(rows(teaching_app, "student_anki_subscriptions")) == 1
    assert rows(teaching_app, "student_anki_progress")[0]["review_count"] == 2
    assert rows(teaching_app, "anki_deck_deletion_audit") == []
