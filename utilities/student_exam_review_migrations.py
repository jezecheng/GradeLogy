"""Forward table rebuilds for student review records tied to exam publications."""


def migrate_review_mastered_status(db):
    """Extend the review status CHECK while preserving IDs, triggers and indexes."""
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' "
        "AND name='student_exam_question_reviews'").fetchone()
    if not row or "mastered" in (row[0] or "").lower():
        return
    savepoint = "student_exam_review_status"
    db.execute(f"SAVEPOINT {savepoint}")
    try:
        db.execute("""CREATE TABLE student_exam_question_reviews_migration(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
          publication_id INTEGER NOT NULL REFERENCES exam_publications(id) ON DELETE CASCADE,
          source_key TEXT NOT NULL,
          selected_parts TEXT NOT NULL DEFAULT '[]',
          status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','reviewed','mastered')),
          revision INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(student_id,exam_id,source_key))""")
        db.execute(
            "INSERT INTO student_exam_question_reviews_migration "
            "SELECT id,student_id,exam_id,publication_id,source_key,selected_parts,status,"
            "revision,created_at,updated_at FROM student_exam_question_reviews")
        for trigger in ("student_exam_review_exam_deleted",
                        "student_exam_review_publication_deleted",
                        "student_exam_review_user_deleted"):
            db.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        db.execute("DROP TABLE student_exam_question_reviews")
        db.execute("ALTER TABLE student_exam_question_reviews_migration "
                   "RENAME TO student_exam_question_reviews")
        db.execute("CREATE INDEX idx_student_exam_review "
                   "ON student_exam_question_reviews(student_id,status)")
        db.execute(
            "CREATE TRIGGER student_exam_review_exam_deleted AFTER DELETE ON exams "
            "BEGIN DELETE FROM student_exam_question_reviews WHERE exam_id=OLD.id; END")
        db.execute(
            "CREATE TRIGGER student_exam_review_publication_deleted "
            "AFTER DELETE ON exam_publications "
            "BEGIN DELETE FROM student_exam_question_reviews "
            "WHERE publication_id=OLD.id; END")
        db.execute(
            "CREATE TRIGGER student_exam_review_user_deleted AFTER DELETE ON users "
            "BEGIN DELETE FROM student_exam_question_reviews "
            "WHERE student_id=OLD.id; END")
        db.execute(f"RELEASE {savepoint}")
    except BaseException:
        db.execute(f"ROLLBACK TO {savepoint}")
        db.execute(f"RELEASE {savepoint}")
        raise
