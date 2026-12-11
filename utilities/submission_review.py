"""Persistence rules for teacher review of AI-graded submissions."""

import json

from grading_service import ACTIVE_STATUSES, latest_operation

ALLOWED_VERDICTS = ("", "对", "半对", "错", "无法判定")


def save_submission_review(db, submission, form, grader, build_summary):
    """Save all question edits and derive whether review is complete or still private."""
    sid = submission["id"]
    for row in db.execute("SELECT id FROM questions WHERE submission_id=?", (sid,)).fetchall():
        qid = row["id"]
        fields = {
            "ocr_text": form.get(f"ocr_{qid}", "").strip(),
            "standard_answer": form.get(f"standard_{qid}", "").strip(),
            "note": form.get(f"note_{qid}", "").strip(),
            "calc_in_range": 1 if form.get(f"calc_in_range_{qid}") else 0,
        }
        # Pages predating verdict editing omit this field; retain their persisted verdict.
        if f"verdict_{qid}" in form:
            verdict = form.get(f"verdict_{qid}", "").strip()
            fields["verdict"] = verdict if verdict in ALLOWED_VERDICTS else ""
        assignments = ", ".join(f"{column}=?" for column in fields)
        db.execute(f"UPDATE questions SET {assignments} WHERE id=?", (*fields.values(), qid))

    pending = db.execute(
        "SELECT COUNT(*) FROM questions WHERE submission_id=? AND reviewed=0", (sid,)).fetchone()[0]
    total = db.execute("SELECT COUNT(*) FROM questions WHERE submission_id=?", (sid,)).fetchone()[0]
    try:
        old_summary = json.loads(submission["ai_summary"] or "null") or {}
    except (TypeError, ValueError):
        old_summary = {}
    summary = build_summary(
        [dict(row) for row in db.execute(
            "SELECT no,verdict FROM questions WHERE submission_id=? ORDER BY id", (sid,))],
        old_summary.get("weak_points") or [], old_summary.get("evaluation", ""),
        old_summary.get("errors") or [])
    operation = latest_operation(db, sid)
    reviewed = bool(total) and not pending and not (
        operation and operation["status"] in ACTIVE_STATUSES)
    reviewed = reviewed and form.get("action") != "draft"
    db.execute(
        "UPDATE submissions SET score='', ai_summary=?, status=?,review_skipped=0, "
        "report_published=CASE WHEN ? THEN report_published ELSE 0 END,grader=?, "
        "updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (json.dumps(summary, ensure_ascii=False), "已批改" if reviewed else "待批改",
         reviewed, grader, sid))
    db.commit()
    public_now = bool(db.execute(
        "SELECT report_published FROM submissions WHERE id=?", (sid,)).fetchone()[0])
    return {
        "reviewed": reviewed,
        "total": total,
        "pending": pending,
        "operation": operation,
        "public_now": public_now,
        "was_published": bool(submission["report_published"]),
    }


def save_question_review(db, question_id, submission_id, payload):
    """Save a single question's review flag and the form values sent with that action."""
    reviewed = 1 if payload.get("reviewed") else 0
    verdict = str(payload.get("verdict", "")).strip()
    if verdict not in ALLOWED_VERDICTS:
        verdict = ""
    db.execute(
        "UPDATE questions SET reviewed=?, verdict=?, ocr_text=?, standard_answer=?, note=?, "
        "calc_in_range=? WHERE id=?",
        (reviewed, verdict,
         str(payload.get("ocr_text", "")).strip(),
         str(payload.get("standard_answer", "")).strip(),
         str(payload.get("note", "")).strip(),
         1 if payload.get("calc_in_range") else 0, question_id))
    db.execute("UPDATE submissions SET review_skipped=0 WHERE id=?", (submission_id,))
    db.commit()
    return {"ok": True, "reviewed": reviewed, "verdict": verdict}
