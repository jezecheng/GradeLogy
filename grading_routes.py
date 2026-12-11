"""Teacher HTTP adapters for manual submission grading and status polling."""

import logging

from flask import abort, flash, g, jsonify, redirect, request, url_for

from grading_service import ACTIVE_STATUSES, latest_operation

log = logging.getLogger("gradelogy.grading")


def register(registry, role_required, *, get_db, own_course, offpeak_block,
             get_setting, enqueue_grading, run_demo_grading):
    @registry.route("/submission/<oid:sid>/grade", methods=["POST"])
    @role_required("teacher")
    def submission_grade(sid):
        """Queue grading or generate local demo data; preserve the caller's return page."""
        db = get_db()
        submission = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
        if not submission:
            abort(404)
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (submission["lecture_id"],)).fetchone()
        course = own_course(lecture["course_id"])
        back = "review" if request.form.get("back") == "review" else "lecture"

        def back_to_page():
            if back == "review":
                return redirect(url_for("submission_review", sid=sid))
            return redirect(url_for("lecture_detail", hid=lecture["id"]))

        if not lecture["answer_pdf"]:
            flash("请先上传教师版标准答案 PDF，再开始批阅。")
            return back_to_page()
        if not (lecture["scope_candidates"] or "").strip() \
                or not (lecture["scope_selected"] or "").strip():
            flash("请先在「作业范围」选择教师版页码并保存，生成题目清单并勾选本讲题目，再开始批阅。")
            return back_to_page()

        block = offpeak_block(g.user["id"])
        if block:
            flash(block)
            return back_to_page()

        if get_setting(g.user["id"], "ai_demo") == "1":
            try:
                result = run_demo_grading(db, sid, g.user["id"], submission, lecture, course)
            except Exception as exc:
                log.exception("演示批阅失败 submission=%s", sid)
                flash(str(exc))
                return back_to_page()
            flash(f"演示模式：未调用 AI，已生成 {len(result['questions'])} 道题，请完成人工复核后手动生成报告")
            return back_to_page()

        _, error = enqueue_grading(g.user["id"], sid, lecture["course_id"], lecture["id"])
        if error:
            flash(error)
            return back_to_page()
        log.info("已加入批阅队列 submission=%s lecture=%s file=%s answer=%s pages=%s",
                 sid, lecture["id"], submission["file_path"], lecture["answer_pdf"],
                 lecture["answer_pages"])
        flash("已加入批阅队列，可以离开本页；完成后回到作业页或核对页查看结果。")
        return back_to_page()

    @registry.route("/lecture/<oid:hid>/grading-status")
    @role_required("teacher")
    def lecture_grading_status(hid):
        """Return each submission's latest grading job for the authorized lecture."""
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        rows = db.execute(
            "SELECT o.submission_id,o.status,o.error FROM ai_operations o "
            "JOIN (SELECT submission_id,MAX(id) AS max_id FROM ai_operations "
            "WHERE operation_type='grade' GROUP BY submission_id) m ON m.max_id=o.id "
            "JOIN submissions s ON s.id=o.submission_id WHERE s.lecture_id=?", (hid,)).fetchall()
        jobs = {str(row["submission_id"]): {
            "status": row["status"], "error": row["error"] or ""} for row in rows}
        return jsonify(jobs=jobs,
                       active=any(job["status"] in ACTIVE_STATUSES for job in jobs.values()))

    @registry.route("/submission/<oid:sid>/grading-status")
    @role_required("teacher")
    def submission_grading_status(sid):
        """Return the latest grading operation after checking course ownership."""
        db = get_db()
        submission = db.execute("SELECT lecture_id FROM submissions WHERE id=?", (sid,)).fetchone()
        if not submission:
            abort(404)
        lecture = db.execute("SELECT course_id FROM lectures WHERE id=?",
                             (submission["lecture_id"],)).fetchone()
        own_course(lecture["course_id"])
        operation = latest_operation(db, sid)
        status = operation["status"] if operation else ""
        return jsonify(status=status, error=(operation["error"] if operation else "") or "",
                       active=status in ACTIVE_STATUSES)
