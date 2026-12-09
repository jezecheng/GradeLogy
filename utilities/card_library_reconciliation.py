"""Read-only preflight report for public-Anki to canonical-card reconciliation.

This module never writes to the supplied connection. It is intended for an
isolated, sanitized database copy or synthetic fixtures; callers must not point
it at a live teaching database without explicit approval.
"""
from collections import Counter, defaultdict

from utilities import anki_dedup
from utilities.card_library_migration import (
    MIGRATION_NAME,
    CardLibraryMigrationError,
    _epoch,
    card_snapshot_fingerprint,
    deck_snapshot_fingerprint,
)


def _dict_rows(db, sql, params=()):
    cursor = db.execute(sql, params)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _groups(rows, key):
    counts = Counter(row[key] for row in rows)
    return {value: count for value, count in counts.items() if count > 1}


def _front_groups(rows):
    counts = Counter()
    for row in rows:
        normalized, _ = anki_dedup.front_fingerprint(row.get("front_html", ""))
        if normalized:
            counts[normalized] += 1
    return counts


def build_reconciliation_report(db):
    """Return aggregate-only migration diagnostics using SELECT statements only.

    The report intentionally omits student IDs, usernames, answer text, and raw
    card content. Exact front collisions are counts for human review, never an
    instruction to merge cards.
    """
    source_decks = _dict_rows(db, "SELECT * FROM anki_decks ORDER BY id")
    source_cards = _dict_rows(db, "SELECT * FROM anki_cards ORDER BY deck_id,sort_order,id")
    source_subscriptions = _dict_rows(
        db, "SELECT student_id,deck_id FROM student_anki_subscriptions ORDER BY deck_id,student_id")
    source_progress = _dict_rows(db, "SELECT * FROM student_anki_progress ORDER BY deck_id,card_id,student_id")
    canonical_decks = _dict_rows(
        db, "SELECT * FROM flashcard_decks WHERE scope='system' ORDER BY id")
    canonical_cards = _dict_rows(
        db, "SELECT c.*,n.tags AS tags,n.updated_at AS note_updated_at,c.position AS sort_order "
        "FROM flashcards c JOIN flashcard_notes n ON n.id=c.note_id "
        "JOIN flashcard_decks d ON d.id=c.deck_id WHERE d.scope='system' ORDER BY c.id")
    canonical_subscriptions = _dict_rows(
        db, "SELECT s.student_id,s.deck_id FROM student_deck_subscriptions s "
        "JOIN flashcard_decks d ON d.id=s.deck_id WHERE d.scope='system' ORDER BY s.deck_id,s.student_id")
    canonical_states = _dict_rows(
        db, "SELECT s.student_id,s.card_id,s.state,s.reps,s.due_at "
        "FROM student_flashcard_states s JOIN flashcards c ON c.id=s.card_id "
        "JOIN flashcard_decks d ON d.id=c.deck_id WHERE d.scope='system'")

    source_deck_ids = {row["id"] for row in source_decks}
    source_card_ids = {row["id"] for row in source_cards}
    source_deck_by_id = {row["id"]: row for row in source_decks}
    source_cards_by_deck = defaultdict(list)
    for card in source_cards:
        source_cards_by_deck[card["deck_id"]].append(card)
    source_card_by_id = {row["id"]: row for row in source_cards}

    target_decks_by_source = defaultdict(list)
    for deck in canonical_decks:
        if deck.get("source_anki_deck_id") is not None:
            target_decks_by_source[deck["source_anki_deck_id"]].append(deck)
    target_cards_by_source = defaultdict(list)
    for card in canonical_cards:
        if card.get("source_anki_card_id") is not None:
            target_cards_by_source[card["source_anki_card_id"]].append(card)
    canonical_deck_by_id = {row["id"]: row for row in canonical_decks}

    invalid_source_deck_refs = sum(card["deck_id"] not in source_deck_ids for card in source_cards)
    invalid_subscription_deck_refs = sum(row["deck_id"] not in source_deck_ids
                                          for row in source_subscriptions)
    invalid_progress_card_refs = sum(row["card_id"] not in source_card_ids for row in source_progress)
    invalid_progress_deck_refs = sum(row["deck_id"] not in source_deck_ids for row in source_progress)
    invalid_progress_card_deck_refs = sum(
        row["card_id"] in source_card_by_id and
        source_card_by_id[row["card_id"]]["deck_id"] != row["deck_id"]
        for row in source_progress)
    invalid_progress_statuses = sum(row["status"] not in ("new", "learning", "mastered")
                                    for row in source_progress)
    invalid_progress_timestamps = 0
    for row in source_progress:
        try:
            _epoch(row.get("next_review_at"))
            _epoch(row.get("last_reviewed_at"))
        except CardLibraryMigrationError:
            invalid_progress_timestamps += 1

    duplicate_deck_mappings = _groups(
        [{"source_id": key} for key, decks in target_decks_by_source.items() for _ in decks], "source_id")
    duplicate_card_mappings = _groups(
        [{"source_id": key} for key, cards in target_cards_by_source.items() for _ in cards], "source_id")
    orphan_target_deck_mappings = sum(key not in source_deck_ids for key in target_decks_by_source)
    orphan_target_card_mappings = sum(key not in source_card_ids for key in target_cards_by_source)
    unmapped_source_decks = sum(not target_decks_by_source.get(deck_id) for deck_id in source_deck_ids)
    unmapped_source_cards = sum(not target_cards_by_source.get(card_id) for card_id in source_card_ids)
    wrong_card_deck_mappings = 0
    for source_card in source_cards:
        targets = target_cards_by_source.get(source_card["id"], [])
        target_decks = target_decks_by_source.get(source_card["deck_id"], [])
        if targets and target_decks and not any(
                card["deck_id"] == deck["id"] for card in targets for deck in target_decks):
            wrong_card_deck_mappings += 1

    deck_snapshot_mismatches = 0
    card_snapshot_mismatches = 0
    for source_id, targets in target_decks_by_source.items():
        source = source_deck_by_id.get(source_id)
        if not source:
            continue
        expected = deck_snapshot_fingerprint(source, source_cards_by_deck.get(source_id, []))
        source_metadata = {
            "name": source["title"], "subject": source["subject"],
            "grade_term": source["grade_term"], "chapter_path": source["chapter_path"],
            "kg_graph_id": source["kg_graph_id"], "ai_provider": source["ai_provider"],
            "ai_model": source["ai_model"], "created_by": source["created_by"],
        }
        if any(deck.get("source_anki_snapshot_hash") != expected or
               any(deck.get(field) != value for field, value in source_metadata.items())
               for deck in targets):
            deck_snapshot_mismatches += 1
    for source_id, targets in target_cards_by_source.items():
        source = source_card_by_id.get(source_id)
        if not source:
            continue
        expected = card_snapshot_fingerprint(source)
        if any(card.get("source_anki_snapshot_hash") != expected or
               card_snapshot_fingerprint(card) != expected for card in targets):
            card_snapshot_mismatches += 1

    canonical_deck_map = {source_id: decks[0]["id"] for source_id, decks in target_decks_by_source.items()
                          if len(decks) == 1}
    canonical_card_map = {source_id: cards[0]["id"] for source_id, cards in target_cards_by_source.items()
                          if len(cards) == 1}
    canonical_memberships = {(row["student_id"], row["deck_id"]) for row in canonical_subscriptions}
    expected_source_memberships = {(row["student_id"], row["deck_id"])
                                   for row in source_subscriptions}
    expected_source_memberships.update((row["student_id"], row["deck_id"])
                                       for row in source_progress)
    expected_memberships = set()
    for row in source_subscriptions:
        target_deck_id = canonical_deck_map.get(row["deck_id"])
        if target_deck_id is not None:
            expected_memberships.add((row["student_id"], target_deck_id))
    for row in source_progress:
        target_deck_id = canonical_deck_map.get(row["deck_id"])
        if target_deck_id is not None:
            expected_memberships.add((row["student_id"], target_deck_id))
    missing_expected_memberships = len(expected_memberships - canonical_memberships)

    canonical_state_keys = {(row["student_id"], row["card_id"]) for row in canonical_states}
    mapped_progress_rows = 0
    missing_progress_states = 0
    expected_state_counts = Counter()
    for progress in source_progress:
        canonical_card_id = canonical_card_map.get(progress["card_id"])
        if canonical_card_id is None:
            continue
        mapped_progress_rows += 1
        expected_state_counts[{
            "new": "new", "learning": "learning", "mastered": "review",
        }.get(progress["status"], "invalid")] += 1
        if (progress["student_id"], canonical_card_id) not in canonical_state_keys:
            missing_progress_states += 1

    source_fronts = _front_groups(source_cards)
    native_cards = [card for card in canonical_cards if card.get("source_anki_card_id") is None]
    native_fronts = _front_groups(native_cards)
    source_duplicate_groups = sum(count > 1 for count in source_fronts.values())
    native_duplicate_groups = sum(count > 1 for count in native_fronts.values())
    cross_catalog_duplicate_groups = sum(
        source_fronts[key] > 0 and native_fronts[key] > 0
        for key in set(source_fronts) & set(native_fronts))

    marker = bool(db.execute(
        "SELECT 1 FROM flashcard_migrations WHERE name=?", (MIGRATION_NAME,)).fetchone())
    source_integrity_errors = sum((
        invalid_source_deck_refs, invalid_subscription_deck_refs,
        invalid_progress_card_refs, invalid_progress_deck_refs,
        invalid_progress_card_deck_refs, invalid_progress_statuses,
        invalid_progress_timestamps,
    ))
    mapping_errors = sum((
        len(duplicate_deck_mappings), len(duplicate_card_mappings),
        orphan_target_deck_mappings, orphan_target_card_mappings, wrong_card_deck_mappings,
        deck_snapshot_mismatches, card_snapshot_mismatches,
    ))
    if marker:
        blockers = []
        if unmapped_source_decks or unmapped_source_cards:
            blockers.append("迁移标记存在但仍有 Anki 来源卡组/卡片未映射")
        if mapping_errors:
            blockers.append("来源映射或快照不一致")
        if missing_progress_states:
            blockers.append("部分 Anki 历史进度没有对应的统一状态行")
        if source_integrity_errors:
            blockers.append("Anki 来源数据存在悬空引用、无效状态或坏时间戳")
        readiness = "post_cutover_review_required" if blockers else "post_cutover_consistent"
    else:
        blockers = []
        if source_integrity_errors:
            blockers.append("Anki 来源数据存在悬空引用、无效状态或坏时间戳")
        if mapping_errors:
            blockers.append("已有的部分迁移映射或快照不一致")
        readiness = "preflight_review_required" if blockers else "preflight_ready"

    return {
        "report_version": 1,
        "read_only": True,
        "cutover_active": marker,
        "readiness": readiness,
        "blockers": blockers,
        "source_counts": {
            "decks": len(source_decks), "cards": len(source_cards),
            "subscriptions": len(source_subscriptions), "progress_rows": len(source_progress),
        },
        "canonical_counts": {
            "system_decks": len(canonical_decks), "system_cards": len(canonical_cards),
            "subscriptions": len(canonical_subscriptions), "state_rows": len(canonical_states),
            "anki_source_decks": sum(deck.get("source_anki_deck_id") is not None
                                      for deck in canonical_decks),
            "anki_source_cards": sum(card.get("source_anki_card_id") is not None
                                      for card in canonical_cards),
        },
        "mapping": {
            "unmapped_source_decks": unmapped_source_decks,
            "unmapped_source_cards": unmapped_source_cards,
            "duplicate_source_deck_mappings": len(duplicate_deck_mappings),
            "duplicate_source_card_mappings": len(duplicate_card_mappings),
            "orphan_target_deck_mappings": orphan_target_deck_mappings,
            "orphan_target_card_mappings": orphan_target_card_mappings,
            "card_to_wrong_deck_mappings": wrong_card_deck_mappings,
            "deck_snapshot_mismatches": deck_snapshot_mismatches,
            "card_snapshot_mismatches": card_snapshot_mismatches,
        },
        "membership": {
            "expected_source_memberships": len(expected_source_memberships),
            "mapped_expected_memberships": len(expected_memberships),
            "missing_expected_memberships": missing_expected_memberships,
        },
        "progress": {
            "mapped_source_rows": mapped_progress_rows,
            "missing_canonical_state_rows": missing_progress_states,
            "expected_canonical_state_counts": dict(sorted(expected_state_counts.items())),
            "invalid_status_rows": invalid_progress_statuses,
            "invalid_timestamp_rows": invalid_progress_timestamps,
        },
        "integrity": {
            "cards_with_missing_source_deck": invalid_source_deck_refs,
            "subscriptions_with_missing_source_deck": invalid_subscription_deck_refs,
            "progress_with_missing_source_card": invalid_progress_card_refs,
            "progress_with_missing_source_deck": invalid_progress_deck_refs,
            "progress_card_deck_mismatches": invalid_progress_card_deck_refs,
        },
        "potential_exact_front_duplicate_groups": {
            "within_public_anki": source_duplicate_groups,
            "within_native_system_cards": native_duplicate_groups,
            "across_catalogs": cross_catalog_duplicate_groups,
        },
    }
