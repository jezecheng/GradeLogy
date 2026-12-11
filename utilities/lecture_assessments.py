"""Teacher-maintained tags and difficulty overrides for lecture question snapshots."""


def save_question_tags(db, lecture_id, candidates, question_key, question_no, raw_tags,
                       scope_items, replace_question_tags):
    """Replace one question's tags; keep validation and index synchronization atomic."""
    valid = {str(item["key"]): str(item["no"]) for item in scope_items(candidates)}
    if question_key not in valid:
        return {"error": "question_missing"}
    saved, error = replace_question_tags(
        db, lecture_id, question_key, valid[question_key] or question_no, raw_tags)
    if error:
        db.rollback()
        return {"error": error}
    db.commit()
    return {"question_no": valid[question_key], "saved": saved}


def save_manual_difficulty(db, lecture_id, candidates, question_key, raw_value,
                           scope_items, analysis_lock):
    """Set or clear a half-star manual override for an existing snapshot question."""
    valid = {str(item["key"]): str(item["no"]) for item in scope_items(candidates)}
    if question_key not in valid:
        return None, "question_missing"
    manual_difficulty = None
    if raw_value:
        try:
            manual_difficulty = float(raw_value)
        except (TypeError, ValueError):
            return None, "invalid_difficulty"
        if (not 1 <= manual_difficulty <= 5
                or abs(manual_difficulty * 2 - round(manual_difficulty * 2)) > 1e-8):
            return None, "invalid_difficulty"

    with analysis_lock:
        db.execute(
            "INSERT INTO question_assessments(lecture_id,question_key,question_no,manual_difficulty) "
            "VALUES(?,?,?,?) ON CONFLICT(lecture_id,question_key) DO UPDATE SET "
            "question_no=excluded.question_no,manual_difficulty=excluded.manual_difficulty,"
            "updated_at=CURRENT_TIMESTAMP",
            (lecture_id, question_key, valid[question_key], manual_difficulty))
        db.execute("DELETE FROM question_assessments WHERE lecture_id=? AND question_key=? "
                   "AND difficulty IS NULL AND manual_difficulty IS NULL",
                   (lecture_id, question_key))
        db.commit()
        row = db.execute(
            "SELECT difficulty,manual_difficulty FROM question_assessments "
            "WHERE lecture_id=? AND question_key=?", (lecture_id, question_key)).fetchone()
    rating = (row["manual_difficulty"] if row and row["manual_difficulty"] is not None
              else row["difficulty"] if row else None)
    return {"rating": rating,
            "manual": bool(row and row["manual_difficulty"] is not None)}, None
