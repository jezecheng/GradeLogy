"""Read/write operations for teacher batch review across one lecture question."""


def question_details(db, lecture_id, question_no, scope_candidates):
    rows = db.execute("""
        SELECT q.id AS question_id, q.no, q.ocr_text, q.standard_answer, q.verdict,
               q.note, q.reviewed, q.confidence, q.ai_comment, q.calc_in_range,
               s.id AS submission_id, s.student_id, s.file_path,
               u.display_name, u.username
        FROM questions q JOIN submissions s ON s.id=q.submission_id
        JOIN users u ON u.id=s.student_id
        WHERE s.lecture_id=? AND q.no=? ORDER BY u.display_name
    """, (lecture_id, question_no)).fetchall()
    stem = standard_answer = ""
    for parent in scope_candidates:
        if not isinstance(parent, dict):
            continue
        if parent.get("no") == question_no or parent.get("key") == question_no:
            stem = parent.get("stem", "")
            break
        for part in parent.get("subquestions") or []:
            if not isinstance(part, dict):
                continue
            parent_key = parent.get("key", parent.get("no"))
            fallback = f"{parent_key}.{scope_candidates.index(parent) + 1}"
            part_key = part.get("key") or fallback
            if part.get("no") == question_no or part_key == question_no:
                stem = part.get("stem", "")
                break
    total = len(rows)
    reviewed_count = sum(1 for row in rows if row["reviewed"])
    high_confidence_count = sum(
        1 for row in rows if row["confidence"] is not None and row["confidence"] >= 0.8)
    confidences = [row["confidence"] for row in rows if row["confidence"] is not None]
    avg_confidence = sum(confidences) / len(confidences) if confidences else None
    verdict_stats = {"对": 0, "半对": 0, "错": 0, "无法判定": 0, "": 0}
    for row in rows:
        verdict = row["verdict"] or ""
        verdict_stats[verdict if verdict in verdict_stats else ""] += 1
        if not standard_answer and row["standard_answer"]:
            standard_answer = row["standard_answer"]
    students = [{
        "question_id": row["question_id"], "submission_id": row["submission_id"],
        "student_id": row["student_id"], "display_name": row["display_name"],
        "username": row["username"], "ocr_text": row["ocr_text"] or "",
        "verdict": row["verdict"] or "", "note": row["note"] or "",
        "reviewed": bool(row["reviewed"]), "confidence": row["confidence"],
        "ai_comment": row["ai_comment"] or "", "calc_in_range": bool(row["calc_in_range"]),
    } for row in rows]
    return {"question_no": question_no, "stem": stem, "standard_answer": standard_answer,
            "total": total, "reviewed_count": reviewed_count,
            "high_confidence_count": high_confidence_count,
            "avg_confidence": avg_confidence, "verdict_stats": verdict_stats,
            "students": students}


def confirm_question(db, lecture_id, question_no, high_confidence_only, threshold):
    if high_confidence_only:
        affected = db.execute("""
            UPDATE questions SET reviewed=1 WHERE id IN (
              SELECT q.id FROM questions q JOIN submissions s ON s.id=q.submission_id
              WHERE s.lecture_id=? AND q.no=? AND q.reviewed=0
                AND q.confidence IS NOT NULL AND q.confidence>=?)
        """, (lecture_id, question_no, threshold)).rowcount
    else:
        affected = db.execute("""
            UPDATE questions SET reviewed=1 WHERE id IN (
              SELECT q.id FROM questions q JOIN submissions s ON s.id=q.submission_id
              WHERE s.lecture_id=? AND q.no=? AND q.reviewed=0)
        """, (lecture_id, question_no)).rowcount
    db.execute("""
        UPDATE submissions SET review_skipped=0 WHERE id IN (
          SELECT DISTINCT s.id FROM submissions s JOIN questions q ON q.submission_id=s.id
          WHERE s.lecture_id=? AND q.no=?)
    """, (lecture_id, question_no))
    db.commit()
    return affected


def update_verdict(db, lecture_id, question_no, verdict, mark_reviewed, question_ids):
    if not question_no:
        return 200, {"ok": False, "error": "缺少题号"}
    if verdict not in ("", "对", "半对", "错", "无法判定"):
        return 200, {"ok": False, "error": "无效的判定值"}
    if not isinstance(question_ids, list):
        return 400, {"ok": False, "error": "题目记录必须是列表"}
    if question_ids:
        try:
            if any(isinstance(value, bool) or not isinstance(value, (int, str))
                   or not str(value).strip().isdecimal() for value in question_ids):
                raise ValueError
            ids = sorted({int(value) for value in question_ids})
            if not ids or ids[0] <= 0 or len(ids) > 500:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            return 400, {"ok": False, "error": "题目记录编号无效"}
        placeholders = ",".join("?" * len(ids))
        scoped = db.execute(
            f"SELECT q.id FROM questions q JOIN submissions s ON s.id=q.submission_id "
            f"WHERE s.lecture_id=? AND q.no=? AND q.id IN ({placeholders})",
            (lecture_id, question_no, *ids)).fetchall()
        if len(scoped) != len(ids):
            return 400, {"ok": False, "error": "所选记录不属于本讲次的当前题目"}
        reviewed_sql = ", reviewed=1" if mark_reviewed else ""
        affected = db.execute(
            f"UPDATE questions SET verdict=?{reviewed_sql} WHERE id IN "
            f"(SELECT q.id FROM questions q JOIN submissions s ON s.id=q.submission_id "
            f"WHERE s.lecture_id=? AND q.no=? AND q.id IN ({placeholders}))",
            (verdict, lecture_id, question_no, *ids)).rowcount
    else:
        reviewed_sql = ", reviewed=1" if mark_reviewed else ""
        affected = db.execute(
            f"UPDATE questions SET verdict=?{reviewed_sql} WHERE id IN "
            "(SELECT q.id FROM questions q JOIN submissions s ON s.id=q.submission_id "
            "WHERE s.lecture_id=? AND q.no=?)", (verdict, lecture_id, question_no)).rowcount
    db.commit()
    return 200, {"ok": True, "affected": affected}
