"""Transactional source-file and answer-page changes for lecture preparation."""


def replace_teacher_answer(db, lecture, upload, confirm_reset, *, allowed_file,
                           save_upload, reset_busy, reset_impact, analysis_lock,
                           advance_generation, invalidate_results):
    """Replace a teacher answer PDF only after task/derived-data guards pass."""
    if not upload or not upload.filename or not allowed_file(upload.filename):
        return {"state": "unchanged"}
    lecture_id, course_id = lecture["id"], lecture["course_id"]
    if reset_busy(db, lecture_id, course_id):
        return {"state": "busy"}
    impact = reset_impact(db, lecture_id)
    if impact["has_derived"] and confirm_reset != "1":
        return {"state": "confirmation_required", "impact": impact}
    try:
        filename = save_upload(upload, course_id, lecture_id)
    except ValueError as exc:
        return {"state": "invalid_upload", "error": str(exc)}
    with analysis_lock:
        advance_generation(lecture_id)
        invalidate_results(db, lecture_id, course_id)
        db.execute(
            "UPDATE lectures SET answer_pdf=?, answer_pages='',scope_candidates='',scope_selected='' "
            "WHERE id=?", (filename, lecture_id))
        db.commit()
    return {"state": "updated", "filename": filename, "impact": impact}


def save_answer_pages(db, lecture, total_pages, raw_pages, confirm_reset, *,
                      analysis_lock, reset_busy, reset_impact,
                      advance_generation, invalidate_results):
    """Save selected answer pages and invalidate stale derived data atomically."""
    lecture_id, course_id = lecture["id"], lecture["course_id"]
    picked = sorted({int(value) for value in raw_pages
                     if value.isdigit() and 1 <= int(value) <= total_pages})
    stored_pages = ",".join(str(page) for page in picked)
    with analysis_lock:
        current = db.execute(
            "SELECT answer_pdf,answer_pages,scope_candidates FROM lectures WHERE id=?",
            (lecture_id,)).fetchone()
        if not current or current["answer_pdf"] != lecture["answer_pdf"]:
            return {"state": "stale"}
        impact = reset_impact(db, lecture_id)
        if reset_busy(db, lecture_id, course_id):
            return {"state": "busy"}
        if impact["has_derived"] and confirm_reset != "1":
            return {"state": "confirmation_required", "impact": impact}
        generation = advance_generation(lecture_id)
        invalidate_results(db, lecture_id, course_id)
        db.execute("UPDATE lectures SET answer_pages=?,scope_candidates='',scope_selected='' "
                   "WHERE id=?", (stored_pages, lecture_id))
        db.commit()
    return {"state": "updated", "picked": picked, "stored_pages": stored_pages,
            "generation": generation, "impact": impact}
