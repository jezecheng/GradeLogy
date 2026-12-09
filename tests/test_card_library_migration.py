"""Synthetic-only migration coverage for the unified student card catalog."""
import sqlite3

import pytest

import app as a
from utilities.card_library_migration import (
    CardLibraryMigrationError,
    MIGRATION_NAME,
    migrate_public_anki_to_flashcards,
    sync_public_anki_decks_to_flashcards,
)
from utilities.card_library_reconciliation import build_reconciliation_report


def _public_deck(db, title="合成公共卡组"):
    return db.execute(
        "INSERT INTO anki_decks(title,subject,grade_term,chapter_path,ai_provider,ai_model,"
        "is_published,created_by) VALUES(?,?,?,?,?,?,1,1)",
        (title, "物理", "八年级下册", "电学", "google", "Gemini synthetic"),
    ).lastrowid


def _public_card(db, deck_id, front, back, card_type="concept_location"):
    return db.execute(
        "INSERT INTO anki_cards(deck_id,card_type,chapter_path,front_html,back_html,"
        "normalized_front_hash,normalized_front_text,keywords_json,easy_mistake_tip,"
        "ai_provider,ai_model,tags,sort_order) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (deck_id, card_type, "电路", front, back, f"hash-{front}", front,
         '["家庭电路"]', "合成易错点", "google", "Gemini synthetic", "电学 家庭电路", 0),
    ).lastrowid


def test_additive_columns_keep_existing_flashcards_and_are_idempotent():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY);
        CREATE TABLE knowledge_graphs(id INTEGER PRIMARY KEY);
        CREATE TABLE flashcard_decks(
          id INTEGER PRIMARY KEY, scope TEXT, owner_id INTEGER, name TEXT,
          description TEXT, subject TEXT, stage TEXT, course_id INTEGER,
          status TEXT, version INTEGER, created_at TEXT, updated_at TEXT);
        CREATE TABLE flashcards(
          id INTEGER PRIMARY KEY, note_id INTEGER, deck_id INTEGER, template TEXT,
          front_html TEXT, back_html TEXT, content_hash TEXT, uid TEXT,
          position INTEGER, created_at TEXT);
        INSERT INTO flashcard_decks VALUES
          (7,'system',NULL,'旧系统组','','物理','','','published',2,'created','updated');
        INSERT INTO flashcards VALUES
          (9,11,7,'basic','旧正面','旧背面','hash','old-uid',1,'created');
    """)

    a.database._migrate_card_library_columns(db)
    a.database._migrate_card_library_columns(db)

    deck = db.execute("SELECT * FROM flashcard_decks WHERE id=7").fetchone()
    card = db.execute("SELECT * FROM flashcards WHERE id=9").fetchone()
    assert (deck["name"], deck["version"], deck["source_anki_deck_id"]) == (
        "旧系统组", 2, None)
    assert (card["front_html"], card["uid"], card["source_anki_card_id"]) == (
        "旧正面", "old-uid", None)
    assert "easy_mistake_tip" in {row[1] for row in db.execute("PRAGMA table_info(flashcards)")}


def test_migration_maps_public_decks_subscriptions_and_progress_idempotently(
        teaching_app, client_for):
    with teaching_app.app_context():
        db = a.get_db()
        deck_id = _public_deck(db)
        learning_card = _public_card(db, deck_id, "系统问题一？", "系统答案一。")
        mastered_card = _public_card(db, deck_id, "系统问题二？", "系统答案二。", "dimension_list")
        db.execute(
            "INSERT INTO student_anki_subscriptions(student_id,deck_id,subscribed_at) "
            "VALUES(3,?,?)", (deck_id, "2026-12-08 09:00:00+08:00"),
        )
        db.executemany(
            "INSERT INTO student_anki_progress(student_id,card_id,deck_id,status,review_count,"
            "last_reviewed_at,next_review_at) VALUES(?,?,?,?,?,?,?)",
            [
                (3, learning_card, deck_id, "learning", 2,
                 "2026-12-08 09:00:00+08:00", "2026-12-09 09:00:00+08:00"),
                (4, mastered_card, deck_id, "mastered", 5,
                 "2026-12-07 09:00:00+08:00", "2026-12-14 09:00:00+08:00"),
            ],
        )
        db.commit()

        first = migrate_public_anki_to_flashcards(db)
        db.commit()
        assert first == {
            "already_migrated": False,
            "decks_created": 1,
            "decks_updated": 0,
            "cards_created": 2,
            "cards_updated": 0,
            # Student 4 had studied before subscribing in public Anki; keep that deck in My Cards.
            "subscriptions_created": 2,
            "progress_created": 2,
            "progress_preserved": 0,
        }

        target_deck = db.execute(
            "SELECT * FROM flashcard_decks WHERE source_anki_deck_id=?", (deck_id,)
        ).fetchone()
        assert target_deck["scope"] == "system"
        assert target_deck["status"] == "published"
        assert target_deck["grade_term"] == "八年级下册"
        assert target_deck["chapter_path"] == "电学"
        assert target_deck["ai_provider"] == "google"

        target_cards = db.execute(
            "SELECT * FROM flashcards WHERE deck_id=? ORDER BY source_anki_card_id",
            (target_deck["id"],),
        ).fetchall()
        assert len(target_cards) == 2
        assert target_cards[0]["uid"] == f"anki:{deck_id}:{learning_card}"
        assert target_cards[1]["card_type"] == "dimension_list"
        assert target_cards[1]["keywords_json"] == '["家庭电路"]'
        assert target_cards[1]["easy_mistake_tip"] == "合成易错点"

        learned_id = target_cards[0]["id"]
        mastered_id = target_cards[1]["id"]
        states = {
            (row["student_id"], row["card_id"]): row
            for row in db.execute("SELECT * FROM student_flashcard_states")
        }
        assert states[(3, learned_id)]["state"] == "learning"
        assert states[(3, learned_id)]["reps"] == 2
        assert states[(4, mastered_id)]["state"] == "review"
        assert states[(4, mastered_id)]["interval_days"] == 7
        assert states[(4, mastered_id)]["reps"] == 5
        assert db.execute(
            "SELECT 1 FROM student_deck_subscriptions WHERE student_id=3 AND deck_id=?",
            (target_deck["id"],),
        ).fetchone()
        assert db.execute(
            "SELECT 1 FROM student_deck_subscriptions WHERE student_id=4 AND deck_id=?",
            (target_deck["id"],),
        ).fetchone()

        student_three_cards = client_for(3).get(
            f"/student/cards?source=system&deck={target_deck['id']}"
        ).get_data(as_text=True)
        student_four_cards = client_for(4).get(
            f"/student/cards?source=system&deck={target_deck['id']}"
        ).get_data(as_text=True)
        assert "系统问题一？" in student_three_cards
        assert "系统问题二？" in student_four_cards
        client_for(3).post(
            f"/student/cards/{learned_id}/review",
            data={"_csrf": "regression-token", "rating": "good"},
        )
        assert db.execute(
            "SELECT reps FROM student_flashcard_states WHERE student_id=3 AND card_id=?",
            (learned_id,),
        ).fetchone()[0] == 3

        second = migrate_public_anki_to_flashcards(db)
        assert second == {"already_migrated": True}
        assert db.execute("SELECT COUNT(*) FROM flashcards WHERE deck_id=?",
                          (target_deck["id"],)).fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM anki_cards WHERE deck_id=?",
                          (deck_id,)).fetchone()[0] == 2
        assert db.execute("SELECT 1 FROM flashcard_migrations WHERE name=?",
                          (MIGRATION_NAME,)).fetchone()


def test_migration_rolls_back_on_invalid_source_timestamp(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        deck_id = _public_deck(db, "损坏时间卡组")
        card_id = _public_card(db, deck_id, "合成问题？", "合成答案。")
        db.execute(
            "INSERT INTO student_anki_progress(student_id,card_id,deck_id,status,review_count,"
            "next_review_at) VALUES(3,?,?, 'learning',1,'not-a-timestamp')",
            (card_id, deck_id),
        )
        db.commit()

        with pytest.raises(CardLibraryMigrationError, match="无法解析 Anki 复习时间"):
            migrate_public_anki_to_flashcards(db)
        db.commit()

        assert db.execute(
            "SELECT 1 FROM flashcard_decks WHERE source_anki_deck_id=?", (deck_id,)
        ).fetchone() is None
        assert db.execute("SELECT 1 FROM flashcard_migrations WHERE name=?",
                          (MIGRATION_NAME,)).fetchone() is None
        assert db.execute("SELECT COUNT(*) FROM anki_cards WHERE deck_id=?",
                          (deck_id,)).fetchone()[0] == 1


def test_successful_cutover_rehearsal_can_roll_back_to_exact_source_snapshot(teaching_app):
    tables = (
        "anki_decks", "anki_cards", "student_anki_subscriptions", "student_anki_progress",
        "flashcard_decks", "flashcard_notes", "flashcards", "student_deck_subscriptions",
        "student_flashcard_states", "student_flashcard_reviews", "flashcard_migrations",
    )
    with teaching_app.app_context():
        db = a.get_db()
        source_deck = _public_deck(db, "回滚演练来源组")
        source_card = _public_card(db, source_deck, "回滚演练题干？", "回滚演练答案")
        db.execute("INSERT INTO student_anki_subscriptions(student_id,deck_id) VALUES(3,?)",
                   (source_deck,))
        db.execute(
            "INSERT INTO student_anki_progress(student_id,card_id,deck_id,status,review_count) "
            "VALUES(3,?,?,'learning',2)", (source_card, source_deck))
        native_deck = db.execute(
            "INSERT INTO flashcard_decks(scope,name,subject,status) "
            "VALUES('system','回滚演练既有组','物理','published')").lastrowid
        a._store_import_cards(db, native_deck,
                              [{"front": "既有原生题干", "back": "既有原生答案"}], source="system")
        db.execute(
            "INSERT INTO student_flashcard_states(student_id,card_id,state,reps,interval_days) "
            "SELECT 4,id,'review',3,5 FROM flashcards WHERE deck_id=?", (native_deck,))
        db.commit()

        def snapshot():
            return {table: [tuple(row) for row in db.execute(
                f"SELECT * FROM {table} ORDER BY rowid")]
                    for table in tables}

        before = snapshot()
        assert not db.execute(
            "SELECT 1 FROM flashcard_migrations WHERE name=?", (MIGRATION_NAME,)
        ).fetchone()
        db.execute("SAVEPOINT isolated_cutover_rehearsal")
        stats = migrate_public_anki_to_flashcards(db)
        report = build_reconciliation_report(db)
        assert stats["decks_created"] == 1 and stats["cards_created"] == 1
        assert report["readiness"] == "post_cutover_consistent"
        assert report["mapping"]["unmapped_source_decks"] == 0
        assert report["progress"]["missing_canonical_state_rows"] == 0

        db.execute("ROLLBACK TO SAVEPOINT isolated_cutover_rehearsal")
        db.execute("RELEASE SAVEPOINT isolated_cutover_rehearsal")
        assert snapshot() == before
        assert not db.execute(
            "SELECT 1 FROM flashcard_migrations WHERE name=?", (MIGRATION_NAME,)
        ).fetchone()


def test_synthetic_sqlite_backup_can_be_migrated_without_touching_source(
        teaching_app, tmp_path):
    with teaching_app.app_context():
        db = a.get_db()
        source_deck = _public_deck(db, "备份演练卡组")
        source_card = _public_card(db, source_deck, "备份演练题干？", "备份演练答案")
        db.execute("INSERT INTO student_anki_subscriptions(student_id,deck_id) VALUES(3,?)",
                   (source_deck,))
        db.execute(
            "INSERT INTO student_anki_progress(student_id,card_id,deck_id,status,review_count) "
            "VALUES(3,?,?,'mastered',4)", (source_card, source_deck))
        db.commit()
        source_path = teaching_app.config["DB_PATH"]
        source_counts = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("anki_decks", "anki_cards", "student_anki_subscriptions",
                          "student_anki_progress", "flashcard_decks", "flashcards")
        }

    backup_path = tmp_path / "synthetic-isolated-copy.sqlite"
    with sqlite3.connect(source_path) as source, sqlite3.connect(backup_path) as backup:
        source.backup(backup)
    with sqlite3.connect(backup_path) as backup:
        backup.row_factory = sqlite3.Row
        stats = migrate_public_anki_to_flashcards(backup)
        backup.commit()
        assert stats["decks_created"] == 1 and stats["cards_created"] == 1
        assert build_reconciliation_report(backup)["readiness"] == "post_cutover_consistent"
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    with sqlite3.connect(source_path) as source:
        source.row_factory = sqlite3.Row
        assert {
            table: source.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in source_counts
        } == source_counts
        assert source.execute(
            "SELECT 1 FROM flashcard_migrations WHERE name=?", (MIGRATION_NAME,)
        ).fetchone() is None


def test_post_cutover_anki_updates_sync_in_place_and_keep_replica_progress(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        deck_id = _public_deck(db, "增量同步卡组")
        source_card_id = _public_card(db, deck_id, "旧系统正面？", "旧系统背面。")
        db.commit()

        # Before the explicit full cutover, normal Anki writes have no shadow side effect.
        before_cutover = sync_public_anki_decks_to_flashcards(db, [deck_id])
        assert before_cutover == {"cutover_active": False}
        assert db.execute(
            "SELECT 1 FROM flashcard_decks WHERE source_anki_deck_id=?", (deck_id,)
        ).fetchone() is None

        migrate_public_anki_to_flashcards(db)
        db.commit()
        target_deck = db.execute(
            "SELECT id,version FROM flashcard_decks WHERE source_anki_deck_id=?", (deck_id,)
        ).fetchone()
        original = db.execute(
            "SELECT id,uid FROM flashcards WHERE source_anki_card_id=?", (source_card_id,)
        ).fetchone()
        db.execute(
            "INSERT INTO student_flashcard_states(student_id,card_id,state,interval_days,reps) "
            "VALUES(3,?,'review',7,4)", (original["id"],),
        )
        db.commit()

        db.execute(
            "UPDATE anki_cards SET front_html=?,back_html=?,normalized_front_hash=?,"
            "normalized_front_text=?,tags=? WHERE id=?",
            ("新系统正面？", "新系统背面。", "updated-front-hash", "新系统正面？",
             "更新 标签", source_card_id),
        )
        new_card_id = _public_card(db, deck_id, "新增系统正面？", "新增系统背面。")
        db.commit()

        synced = sync_public_anki_decks_to_flashcards(db, [deck_id])
        db.commit()
        assert synced["decks_updated"] == 1
        assert synced["cards_updated"] == 1 and synced["cards_created"] == 1
        updated = db.execute(
            "SELECT id,uid,front_html,back_html FROM flashcards WHERE source_anki_card_id=?",
            (source_card_id,),
        ).fetchone()
        assert updated["id"] == original["id"] and updated["uid"] == original["uid"]
        assert updated["front_html"] == "新系统正面？"
        assert db.execute(
            "SELECT reps,interval_days FROM student_flashcard_states "
            "WHERE student_id=3 AND card_id=?", (original["id"],)
        ).fetchone()[:] == (4, 7)
        assert db.execute(
            "SELECT 1 FROM flashcards WHERE source_anki_card_id=?", (new_card_id,)
        ).fetchone()
        version = db.execute(
            "SELECT version FROM flashcard_decks WHERE id=?", (target_deck["id"],)
        ).fetchone()[0]
        assert version == target_deck["version"] + 1

        no_change = sync_public_anki_decks_to_flashcards(db, [deck_id])
        db.commit()
        assert no_change["decks_updated"] == 0 and no_change["cards_updated"] == 0
        assert db.execute(
            "SELECT version FROM flashcard_decks WHERE id=?", (target_deck["id"],)
        ).fetchone()[0] == version


def test_migrated_public_anki_subscription_enters_my_cards_and_keeps_progress(
        teaching_app, client_for, route_url):
    with teaching_app.app_context():
        db = a.get_db()
        deck_id = _public_deck(db, "订阅入口卡组")
        card_id = _public_card(db, deck_id, "订阅入口问题？", "订阅入口答案。")
        db.commit()
        migrated = migrate_public_anki_to_flashcards(db)
        db.commit()
        assert migrated["decks_created"] == 1
        canonical_deck = db.execute(
            "SELECT id FROM flashcard_decks WHERE source_anki_deck_id=?", (deck_id,)
        ).fetchone()["id"]
        canonical_card = db.execute(
            "SELECT id FROM flashcards WHERE source_anki_card_id=?", (card_id,)
        ).fetchone()["id"]

    student = client_for(5)
    legacy = student.get("/anki")
    assert legacy.status_code == 302 and "/student/cards?source=system" in legacy.headers["Location"]
    page = student.get(legacy.headers["Location"]).get_data(as_text=True)
    assert "订阅入口卡组" in page and "加入" in page
    joined = student.post(
        route_url("anki.subscription", deck_id=deck_id),
        data={"_csrf": "regression-token", "action": "subscribe"},
    )
    assert joined.status_code == 302 and "/student/cards" in joined.headers["Location"]
    assert "订阅入口问题？" in student.get(
        f"/student/cards?source=system&deck={canonical_deck}"
    ).get_data(as_text=True)
    assert "/student/cards" in student.get(
        route_url("anki.study", deck_id=deck_id)
    ).headers["Location"]

    student.post(
        f"/student/cards/{canonical_card}/review",
        data={"_csrf": "regression-token", "rating": "good"},
    )
    with teaching_app.app_context():
        db = a.get_db()
        state = db.execute(
            "SELECT reps FROM student_flashcard_states WHERE student_id=5 AND card_id=?",
            (canonical_card,),
        ).fetchone()
        assert state["reps"] == 1
        assert db.execute(
            "SELECT 1 FROM student_anki_subscriptions WHERE student_id=5 AND deck_id=?",
            (deck_id,),
        ).fetchone() is None

    student.post(
        route_url("anki.subscription", deck_id=deck_id),
        data={"_csrf": "regression-token", "action": "unsubscribe"},
    )
    with teaching_app.app_context():
        db = a.get_db()
        assert db.execute(
            "SELECT 1 FROM student_flashcard_states WHERE student_id=5 AND card_id=?",
            (canonical_card,),
        ).fetchone()
        assert db.execute(
            "SELECT 1 FROM student_deck_subscriptions WHERE student_id=5 AND deck_id=?",
            (canonical_deck,),
        ).fetchone() is None

    student.post(
        route_url("anki.subscription", deck_id=deck_id),
        data={"_csrf": "regression-token", "action": "subscribe"},
    )
    assert "订阅入口问题？" in student.get(
        f"/student/cards?source=system&deck={canonical_deck}"
    ).get_data(as_text=True)
