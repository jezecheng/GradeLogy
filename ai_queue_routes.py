"""Teacher-facing overview and cancellation actions for the shared AI task queue."""

import re
from datetime import datetime, timezone

from flask import abort, jsonify, url_for

from utilities.system_bank_workflow import cancel_operation


def _queue_job(row, *, finished=False, get_db, operation_labels, format_display_time):
    operation_type = row["operation_type"]
    label = operation_labels.get(operation_type, operation_type)
    title_parts = []
    lecture_title = row["lecture_title"] if row["lecture_title"] != "未知作业" else ""
    if lecture_title:
        title_parts.append(lecture_title)
    if row["student_name"] and operation_type in ("grade", "report_generate", "report_comment"):
        title_parts.append(row["student_name"])
    if row["graph_name"]:
        title_parts.append(row["graph_name"])
    if row["course_name"] and not lecture_title:
        title_parts.append(row["course_name"])
    title = " · ".join(title_parts) or label

    url = ""
    resource = row["resource_key"] if "resource_key" in row.keys() else ""
    bank_match = re.fullmatch(r"system_bank:([0-9]+)", resource or "")
    if bank_match:
        paper_id = int(bank_match[1])
        paper = get_db().execute(
            "SELECT title FROM system_bank_papers WHERE id=?", (paper_id,)).fetchone()
        if paper:
            title = paper["title"]
            url = url_for("system_bank_paper", pid=paper_id)
    if not url and row["lecture_id"]:
        url = url_for("lecture_detail", hid=row["lecture_id"])
    elif operation_type == "tag_vertical" and row["course_id"]:
        url = url_for("course_detail", cid=row["course_id"])
    elif row["submission_id"] and operation_type in ("report_generate", "report_comment"):
        url = url_for("submission_report", sid=row["submission_id"])
    elif row["material_id"]:
        url = url_for("knowledge_graphs")
    item = {"id": row["id"], "type": operation_type, "label": label,
            "status": row["status"], "title": title, "url": url}
    if finished:
        item["error"] = row["error"] or ""
        item["finished_at"] = format_display_time(
            row["finished_at"], "legacy", "%Y-%m-%d %H:%M:%S")
    return item


def register(registry, role_required, *, get_db, get_teacher_id,
             operation_labels, format_display_time, parse_display_time):
    @registry.route("/ai-queue")
    @registry.route("/grading-queue")
    @role_required("teacher")
    def grading_queue():
        """Return this teacher's active jobs, fresh completions, and recent history."""
        db = get_db()
        teacher_id = get_teacher_id()
        rows = db.execute(
            "SELECT o.id,o.operation_type,o.status,o.started_at,o.finished_at,o.error,o.resource_key,"
            "o.course_id,COALESCE(o.lecture_id, s.lecture_id) AS lecture_id,o.submission_id,o.material_id,"
            "COALESCE(u.display_name,'未知学生') AS student_name,"
            "COALESCE(l.title,'未知作业') AS lecture_title,"
            "COALESCE(c.name,'') AS course_name,"
            "COALESCE(g.name,'') AS graph_name "
            "FROM ai_operations o "
            "LEFT JOIN submissions s ON s.id=o.submission_id "
            "LEFT JOIN users u ON u.id=s.student_id "
            "LEFT JOIN lectures l ON l.id=COALESCE(o.lecture_id, s.lecture_id) "
            "LEFT JOIN courses c ON c.id=COALESCE(o.course_id, l.course_id) "
            "LEFT JOIN kg_materials m ON m.id=o.material_id "
            "LEFT JOIN knowledge_graphs g ON g.id=m.graph_id "
            "WHERE o.teacher_id=? AND o.status IN ('queued','running') ORDER BY o.id",
            (teacher_id,)).fetchall()
        jobs = [_queue_job(row, get_db=get_db, operation_labels=operation_labels,
                           format_display_time=format_display_time) for row in rows]
        finished_sql = (
            "SELECT o.id,o.operation_type,o.status,o.error,o.finished_at,o.course_id,o.resource_key,"
            "COALESCE(o.lecture_id, s.lecture_id) AS lecture_id,o.submission_id,o.material_id,"
            "COALESCE(u.display_name,'未知学生') AS student_name,"
            "COALESCE(l.title,'未知作业') AS lecture_title,"
            "COALESCE(c.name,'') AS course_name,COALESCE(g.name,'') AS graph_name "
            "FROM ai_operations o "
            "LEFT JOIN submissions s ON s.id=o.submission_id "
            "LEFT JOIN users u ON u.id=s.student_id "
            "LEFT JOIN lectures l ON l.id=COALESCE(o.lecture_id, s.lecture_id) "
            "LEFT JOIN courses c ON c.id=COALESCE(o.course_id, l.course_id) "
            "LEFT JOIN kg_materials m ON m.id=o.material_id "
            "LEFT JOIN knowledge_graphs g ON g.id=m.graph_id "
            "WHERE o.teacher_id=? AND o.status IN ('success','failed') AND o.finished_at IS NOT NULL ")
        cutoff = datetime.now(timezone.utc)
        candidates = db.execute(finished_sql + "ORDER BY o.id DESC LIMIT 100", (teacher_id,)).fetchall()
        finished = []
        for row in candidates:
            ended = parse_display_time(row["finished_at"], "legacy")
            if ended is None:
                continue
            age = (cutoff - ended.astimezone(timezone.utc)).total_seconds()
            if 0 <= age < 60:
                finished.append(row)
                if len(finished) == 20:
                    break
        finished_jobs = [_queue_job(row, finished=True, get_db=get_db,
                                    operation_labels=operation_labels,
                                    format_display_time=format_display_time) for row in finished]
        recent = db.execute(finished_sql + "ORDER BY o.id DESC LIMIT 8", (teacher_id,)).fetchall()
        recent_jobs = [_queue_job(row, finished=True, get_db=get_db,
                                  operation_labels=operation_labels,
                                  format_display_time=format_display_time) for row in recent]
        return jsonify({"jobs": jobs, "finished": finished_jobs, "recent": recent_jobs,
                        "active": bool(jobs),
                        "queued": sum(job["status"] == "queued" for job in jobs),
                        "running": sum(job["status"] == "running" for job in jobs)})

    @registry.route("/ai-queue/<int:op_id>", methods=["POST"])
    @role_required("teacher")
    def grading_queue_delete(op_id):
        """Cancel active tasks or delete finished task history owned by this teacher."""
        db = get_db()
        row = db.execute(
            "SELECT id,status,teacher_id,resource_key FROM ai_operations WHERE id=?", (op_id,)
        ).fetchone()
        if not row:
            return jsonify(ok=False, error="任务不存在"), 404
        if row["teacher_id"] != get_teacher_id():
            return jsonify(ok=False, error="无权操作"), 403
        if row["status"] in ("queued", "running"):
            db.execute(
                "UPDATE ai_operations SET status='canceled', finished_at=CURRENT_TIMESTAMP,"
                " error=COALESCE(error,'') || ' | 已由教师取消' WHERE id=?", (op_id,))
            cancel_operation(db, op_id, row["resource_key"])
            db.commit()
            return jsonify(ok=True, canceled=True)
        db.execute("DELETE FROM ai_operations WHERE id=?", (op_id,))
        db.commit()
        return jsonify(ok=True, deleted=True)
