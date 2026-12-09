"""Synthetic-only migration coverage for the unified student card catalog."""
import sqlite3

import pytest

import app as a
from utilities.card_library_migration import (
    CardLibraryMigrationError,
    MIGRATION_NAME,
    migrate_public_anki_to_flashcards,
)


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


def test_migration_maps_public_decks_subscriptions_and_progress_idempotently(teaching_app):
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
            "subscriptions_created": 1,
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
