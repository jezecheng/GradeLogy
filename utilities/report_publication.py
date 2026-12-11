"""Application service for atomically exposing reviewed submission results."""

from grading_service import ACTIVE_STATUSES, latest_operation


def toggle_submission_report(db, submission):
    """Publish or withdraw one report; return (row, published, redirect, error)."""
    sid = submission["id"]
    if not submission["report_published"]:
        counts = db.execute(
            "SELECT COUNT(*),SUM(reviewed=0) FROM questions WHERE submission_id=?",
            (sid,)).fetchone()
        if not counts[0] or (counts[1] and not submission["review_skipped"]):
            return None, None, "review", "全部题目完成人工复核后才能发布报告。"
        operation = latest_operation(db, sid)
        if operation and operation["status"] in ACTIVE_STATUSES:
            return None, None, "review", "批阅任务尚未完成，请稍后再人工复核新结果。"
    if not submission["report_md"]:
        return None, None, "report", "请先生成批改报告，再发布给学生。"

    published = 0 if submission["report_published"] else 1
    db.execute(
        "UPDATE submissions SET report_published=?,"
        "status=CASE WHEN ? THEN '已批改' ELSE status END WHERE id=?",
        (published, published, sid))
    db.commit()
    updated = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
    return updated, bool(published), None, ""


def publish_lecture_reports(db, lecture_id, submission_ids):
    """Publish eligible reports for this lecture; never toggle already-published rows."""
    published, skipped = [], []
    for sid in submission_ids:
        submission = db.execute(
            "SELECT s.*,u.display_name FROM submissions s JOIN users u ON u.id=s.student_id "
            "WHERE s.id=? AND s.lecture_id=?", (sid, lecture_id)).fetchone()
        if not submission:
            continue
        name = submission["display_name"]
        if submission["report_published"]:
            skipped.append(f"{name}（已发布）")
            continue
        report_job = db.execute(
            "SELECT status FROM ai_operations WHERE submission_id=? "
            "AND operation_type='report_generate' ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
        if report_job and report_job["status"] in ACTIVE_STATUSES:
            skipped.append(f"{name}（评阅报告正在生成）")
            continue
        if not submission["report_md"]:
            skipped.append(f"{name}（还没有评阅报告）")
            continue
        counts = db.execute(
            "SELECT COUNT(*),SUM(reviewed=0) FROM questions WHERE submission_id=?",
            (sid,)).fetchone()
        if not counts[0] or (counts[1] and not submission["review_skipped"]):
            skipped.append(f"{name}（人工复核未完成）")
            continue
        operation = latest_operation(db, sid)
        if operation and operation["status"] in ACTIVE_STATUSES:
            skipped.append(f"{name}（批阅任务未完成）")
            continue
        db.execute(
            "UPDATE submissions SET report_published=1,status='已批改' WHERE id=?",
            (sid,))
        published.append(submission)

    db.commit()
    return published, skipped
