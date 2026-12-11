"""Teacher HTTP adapters for single and batch report publication."""

import logging

from flask import abort, flash, g, redirect, request, url_for

from utilities import report_publication

log = logging.getLogger("gradelogy.reports")


def _refresh_weak_points(db, submission_id, update_student_weak_points):
    try:
        refreshed = db.execute("SELECT * FROM submissions WHERE id=?", (submission_id,)).fetchone()
        update_student_weak_points(db, refreshed)
    except Exception:
        log.exception("更新学生薄弱点失败 submission=%s", submission_id)


def register(registry, role_required, *, get_db, own_submission, own_course,
             update_student_weak_points):
    @registry.route("/submission/<oid:sid>/report/publish", methods=["POST"])
    @role_required("teacher")
    def submission_report_publish(sid):
        submission, _lecture, _course = own_submission(sid)
        db = get_db()
        _updated, published, destination, error = report_publication.toggle_submission_report(db, submission)
        if error:
            return _publish_error(error, destination, sid)
        _refresh_weak_points(db, sid, update_student_weak_points)
        flash("评阅报告和逐题批改已一并发布，学生可在「我的学习」里查看。"
              if published else "报告和逐题批改已撤回，学生不再可见。")
        return redirect(url_for("submission_report", sid=sid))

    @registry.route("/lecture/<oid:hid>/reports/publish", methods=["POST"])
    @role_required("teacher")
    def lecture_reports_publish(hid):
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        ids = []
        for raw in request.form.getlist("submission_id"):
            try:
                sid = int(raw)
            except (TypeError, ValueError):
                continue
            if sid > 0 and sid not in ids:
                ids.append(sid)
        if not ids:
            flash("请先勾选要发布的学生报告。")
            return redirect(url_for("lecture_detail", hid=hid))

        published, skipped = report_publication.publish_lecture_reports(db, hid, ids)
        for submission in published:
            _refresh_weak_points(db, submission["id"], update_student_weak_points)
        if published:
            names = "、".join(submission["display_name"] for submission in published)
            flash(f"已向 {len(published)} 位学生发布评阅报告和逐题批改：{names}。")
        if skipped:
            flash("以下报告未发布：" + "；".join(skipped) + "。")
        if not published and not skipped:
            flash("没有找到可发布的报告，请刷新页面后重试。")
        return redirect(url_for("lecture_detail", hid=hid))

    def _publish_error(message, endpoint, sid):
        flash(message)
        if endpoint == "review":
            return redirect(url_for("submission_review", sid=sid))
        return redirect(url_for("submission_report", sid=sid))
