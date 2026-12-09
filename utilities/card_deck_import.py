"""Manual, duplicate-reviewed rich imports into native system flashcard decks."""
import json
import secrets

from utilities import anki, anki_dedup, flashcards
from utilities.card_library_migration import sync_public_anki_decks_to_flashcards
from utilities.time_utils import beijing_now_text


DECK_SNAPSHOT_FIELDS = (
    "id", "version", "scope", "source_anki_deck_id", "name", "subject",
    "grade_term", "chapter_path", "kg_graph_id", "ai_provider", "ai_model",
    "status", "course_id",
)


def deck_snapshot(deck):
    return {key: deck[key] for key in DECK_SNAPSHOT_FIELDS}


def canonical_anki_deck(deck):
    """Adapt a canonical system deck to the shared JSON/TSV parser contract."""
    return {
        "id": deck["id"], "title": deck["name"], "subject": deck["subject"],
        "grade_term": deck["grade_term"], "chapter_path": deck["chapter_path"],
        "kg_graph_id": deck["kg_graph_id"], "ai_provider": deck["ai_provider"],
        "ai_model": deck["ai_model"], "is_published": int(deck["status"] == "published"),
    }


def _target_ref(match):
    return match.get("target_ref") or (
        f"anki:{match['card_id']}" if match.get("card_id") else "")


def _load_target(db, target_ref):
    if target_ref.startswith("flashcard:"):
        raw_id = target_ref.partition(":")[2]
        if not raw_id.isdigit():
            raise anki.AnkiError("覆盖目标无效")
        row = db.execute(
            "SELECT c.*,n.tags AS tags,c.position AS sort_order,n.updated_at,d.name AS deck_title,"
            "d.subject,d.grade_term,d.kg_graph_id,n.id AS canonical_note_id "
            "FROM flashcards c JOIN flashcard_notes n ON n.id=c.note_id "
            "JOIN flashcard_decks d ON d.id=c.deck_id "
            "WHERE c.id=? AND d.scope='system'", (int(raw_id),)).fetchone()
        return dict(row) if row else None
    if target_ref.startswith("anki:"):
        raw_id = target_ref.partition(":")[2]
        if not raw_id.isdigit():
            raise anki.AnkiError("覆盖目标无效")
        row = db.execute(
            "SELECT c.*,d.subject,d.grade_term,d.kg_graph_id,d.title AS deck_title "
            "FROM anki_cards c JOIN anki_decks d ON d.id=c.deck_id WHERE c.id=?",
            (int(raw_id),)).fetchone()
        return dict(row) if row else None
    raise anki.AnkiError("覆盖前请选择已比对的现有卡片")


def _snapshot_card(target_ref, row):
    if target_ref.startswith("flashcard:"):
        row = dict(row, updated_at=row.get("updated_at"),
                   sort_order=row.get("sort_order", row.get("position", 0)))
    return anki_dedup.card_version(row)


def _update_canonical_card(db, row, card, now):
    front, back = card["front_html"], card["back_html"]
    digest = flashcards.content_hash(front, back)
    node_id = anki.link_node(db, row.get("kg_graph_id"), card)
    db.execute(
        "UPDATE flashcard_notes SET front_html=?,back_html=?,tags=?,updated_at=? WHERE id=?",
        (front, back, card["tags"], now, row["note_id"]))
    db.execute(
        "UPDATE flashcards SET front_html=?,back_html=?,content_hash=?,card_type=?,chapter_path=?,"
        "keywords_json=?,easy_mistake_tip=?,kg_node_id=?,ai_provider=?,ai_model=?,"
        "normalized_front_hash=?,normalized_front_text=? WHERE id=?",
        (front, back, digest, card["card_type"], card["chapter_path"], card["keywords_json"],
         card["easy_mistake_tip"], node_id, card["ai_provider"], card["ai_model"],
         card["normalized_front_hash"], card["normalized_front_text"], row["id"]))
    return row["deck_id"]


def _update_anki_card(db, row, card, now):
    card["kg_node_id"] = anki.link_node(db, row.get("kg_graph_id"), card)
    values = [card[key] for key in anki.WRITE_FIELDS]
    db.execute("UPDATE anki_cards SET " + ",".join(key + "=?" for key in anki.WRITE_FIELDS) +
               ",updated_at=? WHERE id=?", values + [now, row["id"]])
    db.execute("UPDATE anki_decks SET updated_at=? WHERE id=?", (now, row["deck_id"]))
    return row["deck_id"]


def commit_batch(db, batch, decisions, user_id):
    """Commit reviewed cards into one native canonical system deck.

    Existing Anki-origin cards can be overwritten through their source row and
    synchronized transactionally; canonical cards retain their ID/UID/progress.
    New cards are written directly to the unified catalog.
    """
    deck_id = batch.get("target_flashcard_deck_id")
    if not isinstance(deck_id, int) or len(decisions) != len(batch["cards"]):
        raise anki.AnkiError("导入批次或确认表单无效")
    counts = {"insert": 0, "overwrite": 0, "skip": 0}
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        deck_row = db.execute(
            "SELECT * FROM flashcard_decks WHERE id=? AND scope='system'", (deck_id,)
        ).fetchone()
        if (not deck_row or deck_snapshot(dict(deck_row)) != batch.get("target_flashcard_snapshot")
                or deck_row["status"] == "archived" or deck_row["source_anki_deck_id"]):
            raise anki.AnkiConflict("系统卡组已变化或使用了 Anki 来源，请重新打开统一导入")
        deck = dict(deck_row)
        validated, touched = [], set()
        for original, decision in zip(batch["cards"], decisions):
            action = decision.get("action")
            if action not in counts:
                raise anki.AnkiError("请逐卡选择新增、覆盖或跳过")
            counts[action] += 1
            if action == "skip":
                validated.append(None)
                continue
            card = anki.normalize_card(decision.get("card", original), batch["deck"])
            target = None
            if action == "overwrite":
                ref = decision.get("target_card_ref") or decision.get("target_card_id")
                if isinstance(ref, int):
                    ref = f"anki:{ref}"
                if not isinstance(ref, str) or ref not in {
                        _target_ref(match) for match in original["matches"]}:
                    raise anki.AnkiError("覆盖目标必须是预览中逐卡比对过的现有卡片")
                match = next(match for match in original["matches"] if _target_ref(match) == ref)
                if not match.get("can_overwrite"):
                    raise anki.AnkiError("此匹配项不能在当前导入流程中覆盖")
                target = _load_target(db, ref)
                if not target or _snapshot_card(ref, target) != match.get("version"):
                    raise anki.AnkiConflict("覆盖目标已变化，请重新查重并确认")
                if target["subject"] != deck["subject"]:
                    raise anki.AnkiConflict("覆盖目标学科已变化，请重新查重")
            validated.append((card, target))

        active = [(i, item) for i, item in enumerate(validated) if item is not None]
        if not active:
            db.rollback()
            return deck_id, counts
        fresh = anki_dedup.check_cards_duplicates(
            deck["subject"], deck["grade_term"], [item[0] for _, item in active],
            deck_id, db=db, target_deck_kind="flashcard", allow_flashcard_overwrite=True)
        for (index, (_, target)), checked in zip(active, fresh):
            original = batch["cards"][index]
            known = {_target_ref(match): match["version"] for match in original["matches"]
                     if match.get("card_id") is not None}
            original_incoming = {match["incoming_index"] for match in original["matches"]
                                 if match.get("card_id") is None}
            target_ref = None
            if target:
                target_ref = (f"flashcard:{target['id']}" if target.get("canonical_note_id")
                              else f"anki:{target['id']}")
            for match in checked["matches"]:
                ref = _target_ref(match)
                if target and ref == target_ref:
                    continue
                if ref and known.get(ref) != match["version"]:
                    raise anki.AnkiConflict("编辑后出现新的或已变化的重复卡片，请重新预览")
                if not ref and match.get("incoming_index") not in original_incoming:
                    raise anki.AnkiConflict("编辑后出现新的批次内重复，请重新预览")

        now = beijing_now_text()
        position = db.execute(
            "SELECT COALESCE(MAX(position),0) FROM flashcards WHERE deck_id=?", (deck_id,)
        ).fetchone()[0]
        anki_decks_touched = set()
        for item in validated:
            if item is None:
                continue
            card, target = item
            if target:
                if target.get("canonical_note_id"):
                    touched.add(_update_canonical_card(db, target, card, now))
                else:
                    anki_decks_touched.add(_update_anki_card(db, target, card, now))
            else:
                node_id = anki.link_node(db, deck.get("kg_graph_id"), card)
                note = db.execute(
                    "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source,created_at,updated_at) "
                    "VALUES(?,?,?,?, 'system',?,?)",
                    (deck_id, card["front_html"], card["back_html"], card["tags"], now, now))
                position += 1
                db.execute(
                    "INSERT INTO flashcards(note_id,deck_id,template,front_html,back_html,content_hash,uid,"
                    "card_type,chapter_path,keywords_json,easy_mistake_tip,kg_node_id,ai_provider,ai_model,"
                    "normalized_front_hash,normalized_front_text,position,created_at) "
                    "VALUES(?,?,'basic',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (note.lastrowid, deck_id, card["front_html"], card["back_html"],
                     flashcards.content_hash(card["front_html"], card["back_html"]),
                     secrets.token_hex(12), card["card_type"], card["chapter_path"],
                     card["keywords_json"], card["easy_mistake_tip"], node_id,
                     card["ai_provider"], card["ai_model"], card["normalized_front_hash"],
                     card["normalized_front_text"], position, now))
                touched.add(deck_id)
        if touched:
            for touched_id in touched:
                db.execute("UPDATE flashcard_decks SET version=version+1,updated_at=? WHERE id=?",
                           (now, touched_id))
        if anki_decks_touched:
            sync_public_anki_decks_to_flashcards(db, anki_decks_touched)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return deck_id, counts
