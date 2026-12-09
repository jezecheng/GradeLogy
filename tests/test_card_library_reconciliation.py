"""Read-only cutover reconciliation reports use isolated synthetic databases."""
import json

import app as a
from tests.test_card_library_migration import _public_card, _public_deck
from utilities.card_library_migration import migrate_public_anki_to_flashcards
from utilities.card_library_reconciliation import build_reconciliation_report


def _native_card(db, front, back):
    deck = db.execute(
        "INSERT INTO flashcard_decks(scope,name,subject,status) "
        "VALUES('system','合成原生卡组','物理','published')").lastrowid
    a._store_import_cards(db, deck, [{"front": front, "back": back, "tags": "电学"}], source="system")
    return deck


def test_preflight_report_is_read_only_and_counts_mappings_duplicates_and_progress(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        deck = _public_deck(db, "审计合成来源组")
        card = _public_card(db, deck, "同一前面题干？", "来源答案")
        db.execute("INSERT INTO student_anki_subscriptions(student_id,deck_id) VALUES(3,?)", (deck,))
        db.execute(
            "INSERT INTO student_anki_progress(student_id,card_id,deck_id,status,review_count) "
            "VALUES(3,?,?,'learning',2)", (card, deck))
        _native_card(db, "同一前面题干？", "原生系统卡答案")
        db.commit()
        before = {
            table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1")]
            for table in ("anki_decks", "anki_cards", "student_anki_subscriptions",
                          "student_anki_progress", "flashcard_decks", "flashcards",
                          "student_deck_subscriptions", "student_flashcard_states",
                          "flashcard_migrations")
        }
        changes_before = db.total_changes
        report = build_reconciliation_report(db)
        after = {
            table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1")]
            for table in before
        }
        assert report["read_only"] is True
        assert report["cutover_active"] is False
        assert report["readiness"] == "preflight_ready"
        assert report["source_counts"] == {
            "decks": 1, "cards": 1, "subscriptions": 1, "progress_rows": 1,
        }
        assert report["mapping"]["unmapped_source_decks"] == 1
        assert report["mapping"]["unmapped_source_cards"] == 1
        assert report["membership"]["expected_source_memberships"] == 1
        assert report["potential_exact_front_duplicate_groups"]["across_catalogs"] == 1
        assert after == before
        assert db.total_changes == changes_before
        serialized = json.dumps(report, ensure_ascii=False)
        assert "同一前面题干" not in serialized and "student_id" not in serialized


def test_post_cutover_report_checks_source_snapshots_and_mapped_progress(teaching_app):
    with teaching_app.app_context():
        db = a.get_db()
        deck = _public_deck(db, "迁移审计来源组")
        card = _public_card(db, deck, "迁移审计题干？", "迁移审计答案")
        db.execute("INSERT INTO student_anki_subscriptions(student_id,deck_id) VALUES(3,?)", (deck,))
        db.execute(
            "INSERT INTO student_anki_progress(student_id,card_id,deck_id,status,review_count) "
            "VALUES(3,?,?,'mastered',6)", (card, deck))
        db.commit()
        migrate_public_anki_to_flashcards(db)
        db.commit()
        consistent = build_reconciliation_report(db)
        assert consistent["cutover_active"] is True
        assert consistent["readiness"] == "post_cutover_consistent"
        assert consistent["mapping"]["unmapped_source_decks"] == 0
        assert consistent["mapping"]["unmapped_source_cards"] == 0
        assert consistent["mapping"]["deck_snapshot_mismatches"] == 0
        assert consistent["mapping"]["card_snapshot_mismatches"] == 0
        assert consistent["progress"]["mapped_source_rows"] == 1
        assert consistent["progress"]["missing_canonical_state_rows"] == 0
        assert consistent["progress"]["expected_canonical_state_counts"] == {"review": 1}

        canonical_card = db.execute(
            "SELECT id FROM flashcards WHERE source_anki_card_id=?", (card,)).fetchone()[0]
        db.execute("UPDATE flashcards SET back_html='synthetic tamper' WHERE id=?", (canonical_card,))
        db.commit()
        inconsistent = build_reconciliation_report(db)
        assert inconsistent["readiness"] == "post_cutover_review_required"
        assert inconsistent["mapping"]["card_snapshot_mismatches"] == 1
        assert "来源映射或快照不一致" in inconsistent["blockers"]
