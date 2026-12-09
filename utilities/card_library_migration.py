"""Explicit, reversible-source migration from public Anki tables to flashcard tables.

This adapter is intentionally not called during application startup. Rollout must
first be rehearsed on an isolated database copy and performed as an explicit
cutover; source ``anki_*`` rows remain intact for reconciliation and rollback.
"""
from datetime import datetime

from utilities.flashcards import content_hash
from utilities.time_utils import BEIJING_TZ


MIGRATION_NAME = "public_anki_to_flashcards_v1"


class CardLibraryMigrationError(ValueError):
    """The source catalog is inconsistent and cannot be migrated safely."""


def _rows(db, sql, params=()):
    cursor = db.execute(sql, params)
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _row(db, sql, params=()):
    rows = _rows(db, sql, params)
    return rows[0] if rows else None


def _epoch(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise CardLibraryMigrationError(f"无法解析 Anki 复习时间：{value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BEIJING_TZ)
    return int(parsed.timestamp())


def migrate_public_anki_to_flashcards(db):
    """Copy public Anki decks, cards, subscriptions and progress into the
    unified flashcard model using stable source IDs.

    The caller owns the connection and transaction. A savepoint makes partial
    failures atomic. The migration is one-shot; it never deletes or mutates the
    original ``anki_*`` tables. It must be run only after the write cutover is
    planned, not on normal app startup.
    """
    marker = db.execute(
        "SELECT 1 FROM flashcard_migrations WHERE name=?", (MIGRATION_NAME,)
    ).fetchone()
    if marker:
        return {"already_migrated": True}

    stats = {
        "already_migrated": False,
        "decks_created": 0,
        "decks_updated": 0,
        "cards_created": 0,
        "cards_updated": 0,
        "subscriptions_created": 0,
        "progress_created": 0,
        "progress_preserved": 0,
    }
    deck_map = {}
    card_map = {}
    db.execute("SAVEPOINT public_anki_to_flashcards")
    try:
        source_decks = _rows(db, "SELECT * FROM anki_decks ORDER BY id")
        for source in source_decks:
            deck_id = source["id"]
            target = _row(
                db,
                "SELECT id FROM flashcard_decks WHERE source_anki_deck_id=?",
                (deck_id,),
            )
            status = "published" if source["is_published"] else "draft"
            values = (
                source["created_by"], source["title"], source["subject"],
                source["grade_term"], source["chapter_path"], source["kg_graph_id"],
                source["ai_provider"], source["ai_model"], deck_id, status,
                source["updated_at"],
            )
            if target:
                canonical_deck_id = target["id"]
                db.execute(
                    "UPDATE flashcard_decks SET created_by=?,name=?,subject=?,grade_term=?,"
                    "chapter_path=?,kg_graph_id=?,ai_provider=?,ai_model=?,status=?,updated_at=? "
                    "WHERE id=?",
                    (*values[:8], values[9], values[10], canonical_deck_id),
                )
                stats["decks_updated"] += 1
            else:
                cursor = db.execute(
                    "INSERT INTO flashcard_decks(scope,owner_id,created_by,name,subject,stage,"
                    "grade_term,chapter_path,kg_graph_id,ai_provider,ai_model,source_anki_deck_id,"
                    "course_id,status,version,updated_at) "
                    "VALUES('system',NULL,?,?,?,'',?,?,?,?,?,?,NULL,?,1,?)",
                    (source["created_by"], source["title"], source["subject"],
                     source["grade_term"], source["chapter_path"], source["kg_graph_id"],
                     source["ai_provider"], source["ai_model"], deck_id, status,
                     source["updated_at"]),
                )
                canonical_deck_id = cursor.lastrowid
                stats["decks_created"] += 1
            deck_map[deck_id] = canonical_deck_id

        source_cards = _rows(db, "SELECT * FROM anki_cards ORDER BY deck_id,sort_order,id")
        for source in source_cards:
            source_card_id = source["id"]
            canonical_deck_id = deck_map.get(source["deck_id"])
            if canonical_deck_id is None:
                raise CardLibraryMigrationError(
                    f"Anki 卡片 {source_card_id} 引用了不存在的卡组 {source['deck_id']}"
                )
            target = _row(
                db,
                "SELECT id,note_id,uid FROM flashcards WHERE source_anki_card_id=?",
                (source_card_id,),
            )
            card_hash = content_hash(source["front_html"], source["back_html"])
            if target:
                canonical_card_id = target["id"]
                note_id = target["note_id"]
                db.execute(
                    "UPDATE flashcard_notes SET deck_id=?,front_html=?,back_html=?,tags=?,"
                    "source='system',updated_at=? WHERE id=?",
                    (canonical_deck_id, source["front_html"], source["back_html"],
                     source["tags"], source["updated_at"], note_id),
                )
                db.execute(
                    "UPDATE flashcards SET note_id=?,deck_id=?,template='basic',front_html=?,"
                    "back_html=?,content_hash=?,card_type=?,chapter_path=?,keywords_json=?,"
                    "easy_mistake_tip=?,kg_node_id=?,ai_provider=?,ai_model=?,"
                    "normalized_front_hash=?,normalized_front_text=?,position=? WHERE id=?",
                    (note_id, canonical_deck_id, source["front_html"], source["back_html"],
                     card_hash, source["card_type"], source["chapter_path"],
                     source["keywords_json"], source["easy_mistake_tip"], source["kg_node_id"],
                     source["ai_provider"], source["ai_model"],
                     source["normalized_front_hash"], source["normalized_front_text"],
                     source["sort_order"], canonical_card_id),
                )
                stats["cards_updated"] += 1
            else:
                note = db.execute(
                    "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source,"
                    "created_at,updated_at) VALUES(?,?,?,?,'system',?,?)",
                    (canonical_deck_id, source["front_html"], source["back_html"],
                     source["tags"], source["created_at"], source["updated_at"]),
                )
                cursor = db.execute(
                    "INSERT INTO flashcards(note_id,deck_id,template,front_html,back_html,"
                    "content_hash,uid,card_type,chapter_path,keywords_json,easy_mistake_tip,"
                    "kg_node_id,ai_provider,ai_model,normalized_front_hash,normalized_front_text,"
                    "source_anki_card_id,position,created_at) "
                    "VALUES(?,?,'basic',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (note.lastrowid, canonical_deck_id, source["front_html"], source["back_html"],
                     card_hash, f"anki:{source['deck_id']}:{source_card_id}", source["card_type"],
                     source["chapter_path"], source["keywords_json"], source["easy_mistake_tip"],
                     source["kg_node_id"], source["ai_provider"], source["ai_model"],
                     source["normalized_front_hash"], source["normalized_front_text"],
                     source_card_id, source["sort_order"], source["created_at"]),
                )
                canonical_card_id = cursor.lastrowid
                stats["cards_created"] += 1
            card_map[source_card_id] = canonical_card_id

        for subscription in _rows(
                db, "SELECT student_id,deck_id,subscribed_at FROM student_anki_subscriptions"):
            canonical_deck_id = deck_map.get(subscription["deck_id"])
            if canonical_deck_id is None:
                raise CardLibraryMigrationError(
                    f"Anki 订阅引用了不存在的卡组 {subscription['deck_id']}"
                )
            cursor = db.execute(
                "INSERT OR IGNORE INTO student_deck_subscriptions(student_id,deck_id,added_at) "
                "VALUES(?,?,?)",
                (subscription["student_id"], canonical_deck_id, subscription["subscribed_at"]),
            )
            stats["subscriptions_created"] += max(cursor.rowcount, 0)

        for progress in _rows(db, "SELECT * FROM student_anki_progress"):
            canonical_card_id = card_map.get(progress["card_id"])
            if canonical_card_id is None:
                raise CardLibraryMigrationError(
                    f"Anki 进度引用了不存在的卡片 {progress['card_id']}"
                )
            status = {"new": "new", "learning": "learning", "mastered": "review"}.get(
                progress["status"]
            )
            if status is None:
                raise CardLibraryMigrationError(
                    f"Anki 卡片 {progress['card_id']} 的进度状态无效：{progress['status']}"
                )
            interval_days = {"new": 0.0, "learning": 1.0, "mastered": 7.0}[progress["status"]]
            cursor = db.execute(
                "INSERT OR IGNORE INTO student_flashcard_states(student_id,card_id,state,step,"
                "interval_days,ease,due_at,reps,lapses,suspended,last_reviewed_at) "
                "VALUES(?,?,?,0,?,2.5,?,?,0,0,?)",
                (progress["student_id"], canonical_card_id, status, interval_days,
                 _epoch(progress["next_review_at"]), progress["review_count"],
                 progress["last_reviewed_at"]),
            )
            if cursor.rowcount > 0:
                stats["progress_created"] += 1
            else:
                stats["progress_preserved"] += 1

        db.execute("INSERT INTO flashcard_migrations(name) VALUES(?)", (MIGRATION_NAME,))
        db.execute("RELEASE SAVEPOINT public_anki_to_flashcards")
    except BaseException:
        db.execute("ROLLBACK TO SAVEPOINT public_anki_to_flashcards")
        db.execute("RELEASE SAVEPOINT public_anki_to_flashcards")
        raise
    return stats
