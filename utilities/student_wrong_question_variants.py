"""Persistence and rate-limit rules for variants generated from notebook cards."""


def reserve_request(db, student_id, source_type, record_id):
    """Atomically enforce per-question and per-day quotas before a model call."""
    db.execute("BEGIN IMMEDIATE")
    per_question = db.execute(
        "SELECT COUNT(*) FROM student_variant_requests WHERE student_id=? AND source_type=? "
        "AND record_id=? AND created_at>=datetime('now','-1 hour')",
        (student_id, source_type, record_id)).fetchone()[0]
    per_day = db.execute("SELECT COUNT(*) FROM student_variant_requests WHERE student_id=? "
                         "AND created_at>=datetime('now','-1 day')", (student_id,)).fetchone()[0]
    if per_question >= 3 or per_day >= 10:
        db.rollback()
        return False
    db.execute("DELETE FROM student_variant_requests WHERE created_at<datetime('now','-30 days')")
    db.execute("INSERT INTO student_variant_requests(student_id,source_type,record_id) VALUES(?,?,?)",
               (student_id, source_type, record_id))
    db.commit()
    return True


def save_generated_variants(db, student_id, source_type, record_id, subject, model, variants):
    stored = []
    for variant in variants:
        cursor = db.execute(
            "INSERT INTO student_variant_questions(student_id,source_type,source_record_id,subject,title,stem,answer,solution,model) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (student_id, source_type, record_id, subject, variant["title"], variant["stem"],
             variant["answer"], variant["solution"], model))
        generated_at = db.execute(
            "SELECT generated_at FROM student_variant_questions WHERE id=?",
            (cursor.lastrowid,)).fetchone()["generated_at"]
        stored.append({**variant, "id": cursor.lastrowid, "model": model,
                       "generated_at": generated_at})
    db.commit()
    return stored


def list_saved_variants(db, student_id):
    return [dict(row) for row in db.execute(
        "SELECT id,subject,title,stem,answer,solution,model,generated_at,saved_at "
        "FROM student_variant_questions WHERE student_id=? AND saved_at<>'' "
        "ORDER BY saved_at DESC,id DESC", (student_id,))]


def save_variant(db, student_id, variant_id):
    changed = db.execute(
        "UPDATE student_variant_questions SET saved_at=COALESCE(NULLIF(saved_at,''),CURRENT_TIMESTAMP) "
        "WHERE id=? AND student_id=?", (variant_id, student_id)).rowcount
    if not changed:
        return None
    db.commit()
    return db.execute("SELECT saved_at FROM student_variant_questions WHERE id=? AND student_id=?",
                      (variant_id, student_id)).fetchone()["saved_at"]
