"""Forward-compatible legacy migrations for the shared flashcard library."""

import hashlib
import html
import re
import time


def add_card_library_columns(db):
    """Add catalog/source metadata without changing existing cards or progress."""
    additions = {
        "flashcard_decks": (
            ("created_by", "INTEGER REFERENCES users(id) ON DELETE SET NULL"),
            ("grade_term", "TEXT NOT NULL DEFAULT ''"),
            ("chapter_path", "TEXT NOT NULL DEFAULT ''"),
            ("kg_graph_id", "INTEGER REFERENCES knowledge_graphs(id) ON DELETE SET NULL"),
            ("ai_provider", "TEXT NOT NULL DEFAULT 'manual'"),
            ("ai_model", "TEXT NOT NULL DEFAULT ''"),
            ("source_anki_deck_id", "INTEGER DEFAULT NULL"),
            ("source_anki_snapshot_hash", "TEXT NOT NULL DEFAULT ''"),
        ),
        "flashcards": (
            ("card_type", "TEXT NOT NULL DEFAULT 'basic'"),
            ("chapter_path", "TEXT NOT NULL DEFAULT ''"),
            ("keywords_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("easy_mistake_tip", "TEXT NOT NULL DEFAULT ''"),
            ("kg_node_id", "INTEGER REFERENCES kg_nodes(id) ON DELETE SET NULL"),
            ("ai_provider", "TEXT NOT NULL DEFAULT 'manual'"),
            ("ai_model", "TEXT NOT NULL DEFAULT ''"),
            ("normalized_front_hash", "TEXT NOT NULL DEFAULT ''"),
            ("normalized_front_text", "TEXT NOT NULL DEFAULT ''"),
            ("source_anki_card_id", "INTEGER DEFAULT NULL"),
            ("source_anki_snapshot_hash", "TEXT NOT NULL DEFAULT ''"),
        ),
    }
    for table, columns in additions.items():
        existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns:
            if name not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                existing.add(name)
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_flashcard_decks_anki_source "
        "ON flashcard_decks(source_anki_deck_id) WHERE source_anki_deck_id IS NOT NULL")
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_flashcards_anki_source "
        "ON flashcards(source_anki_card_id) WHERE source_anki_card_id IS NOT NULL")


def add_legacy_scheduling_columns(db):
    """Add Anki-style schedule columns and translate legacy mastery once per row."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(student_flashcards)")}
    if not columns:
        return
    for column, ddl in (("state", "TEXT NOT NULL DEFAULT 'new'"),
                        ("step", "INTEGER NOT NULL DEFAULT 0"),
                        ("interval_days", "REAL NOT NULL DEFAULT 0"),
                        ("ease", "REAL NOT NULL DEFAULT 2.5"),
                        ("due_at", "INTEGER DEFAULT NULL"),
                        ("suspended", "INTEGER NOT NULL DEFAULT 0")):
        if column not in columns:
            db.execute(f"ALTER TABLE student_flashcards ADD COLUMN {column} {ddl}")
            columns.add(column)
    if "mastery" in columns:
        now = int(time.time())
        db.execute("UPDATE student_flashcards SET state=CASE mastery "
                   "WHEN 2 THEN 'review' WHEN 1 THEN 'learning' ELSE 'new' END "
                   "WHERE state='new'")
        db.execute("UPDATE student_flashcards SET interval_days=21 "
                   "WHERE state='review' AND interval_days=0")
        db.execute("UPDATE student_flashcards SET due_at=? "
                   "WHERE due_at IS NULL AND state='learning'", (now,))
        db.execute("UPDATE student_flashcards SET due_at=? "
                   "WHERE due_at IS NULL AND state='review'", (now + 21 * 86400,))


def flashcard_content_hash(front_html, back_html, template="basic"):
    text = re.sub(r"<[^>]+>", " ", f"{template} {front_html or ''} {back_html or ''}")
    text = " ".join(html.unescape(text).split())
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def migrate_legacy_flashcards_to_decks(db):
    """Copy legacy cards once, preserving their IDs and review history."""
    if db.execute(
            "SELECT 1 FROM flashcard_migrations WHERE name='legacy_v1'").fetchone():
        return
    legacy = db.execute(
        "SELECT * FROM student_flashcards ORDER BY student_id,id").fetchall()
    deck_cache = {}
    for row in legacy:
        student_id = row["student_id"]
        subject = (row["subject"] or "").strip()
        key = (student_id, subject)
        deck_id = deck_cache.get(key)
        if not deck_id:
            name = subject or "我的导入"
            found = db.execute(
                "SELECT id FROM flashcard_decks WHERE scope='personal' "
                "AND owner_id=? AND name=?", (student_id, name)).fetchone()
            if found:
                deck_id = found["id"]
            else:
                cursor = db.execute(
                    "INSERT INTO flashcard_decks(scope,owner_id,name,description,subject,stage,status) "
                    "VALUES('personal',?,?,'',?,'','published')",
                    (student_id, name, subject))
                deck_id = cursor.lastrowid
            deck_cache[key] = deck_id
        if db.execute("SELECT 1 FROM flashcards WHERE id=?", (row["id"],)).fetchone():
            continue
        note = db.execute(
            "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source) "
            "VALUES(?,?,?,?,'import')",
            (deck_id, row["front_html"], row["back_html"], row["tags"] or ""))
        db.execute(
            "INSERT INTO flashcards(id,note_id,deck_id,template,front_html,back_html,"
            "content_hash,uid,position) VALUES(?,?,?,'basic',?,?,?,?,?)",
            (row["id"], note.lastrowid, deck_id, row["front_html"], row["back_html"],
             flashcard_content_hash(row["front_html"], row["back_html"]),
             f"legacy-{row['id']}", row["id"]))
        db.execute(
            "INSERT INTO student_flashcard_states(student_id,card_id,state,step,interval_days,"
            "ease,due_at,reps,lapses,suspended,last_reviewed_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (student_id, row["id"], row["state"] or "new", row["step"] or 0,
             row["interval_days"] or 0, row["ease"] or 2.5, row["due_at"],
             row["reps"] or 0, row["lapses"] or 0, row["suspended"] or 0,
             row["last_reviewed_at"]))
    db.execute("INSERT INTO flashcard_migrations(name) VALUES('legacy_v1')")
