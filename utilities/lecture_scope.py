"""State transitions for saving the selected grading scope of a lecture."""

import json


def save_scope(db, lecture, raw_keys, raw_tolerance, confirm_reset, *, analysis_lock,
               parse_tolerance, row_tolerance, normalize_selection, scope_items,
               reset_busy, reset_impact, advance_generation, invalidate_results,
               auto_enqueue):
    """Validate and persist a selection, guarding destructive resets and stale jobs."""
    lecture_id, course_id = lecture["id"], lecture["course_id"]
    tolerance = parse_tolerance(raw_tolerance, row_tolerance(lecture))
    try:
        candidates = json.loads(lecture["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    keys = normalize_selection(candidates, raw_keys)
    if not keys:
        db.execute("UPDATE lectures SET calc_tolerance=? WHERE id=?", (tolerance, lecture_id))
        db.commit()
        return {"error": "no_selection"}

    selected_json = json.dumps(keys, ensure_ascii=False)
    with analysis_lock:
        current = db.execute("SELECT scope_selected FROM lectures WHERE id=?", (lecture_id,)).fetchone()
        try:
            old_keys = json.loads(current["scope_selected"] or "[]") if current else []
        except (TypeError, ValueError):
            old_keys = []
        changed = set(map(str, old_keys)) != set(keys)
        if changed and reset_busy(db, lecture_id, course_id):
            return {"error": "busy"}
        impact = reset_impact(db, lecture_id)
        if changed and impact["has_derived"] and confirm_reset != "1":
            return {"error": "confirmation_required", "impact": impact}
        if changed:
            advance_generation(lecture_id)
            invalidate_results(db, lecture_id, course_id)
        db.execute("UPDATE lectures SET scope_selected=?, calc_tolerance=? WHERE id=?",
                   (selected_json, tolerance, lecture_id))
        db.commit()

    queued = auto_enqueue(lecture_id)
    return {"selected_count": len(scope_items(candidates, keys)), "queued": queued}
