"""Teacher HTTP adapters for whole-submission and per-question review saves."""

import logging

from flask import abort, flash, g, jsonify, redirect, request, url_for

from grading_service import ACTIVE_STATUSES
from utilities import submission_review

log = logging.getLogger("gradelogy.submission_review")


def _refresh_weak_points(db, sid, student_id, update_student_weak_points):
    try:
        current = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
        update_student_weak_points(db, current)
    except Exception:
        log.exception("更新学生薄弱点失败 submission=%s student=%s", sid, student_id)


def register(registry, role_required, *, get_db, own_course, build_summary,
             update_student_weak_points):
    @registry.route("/submission/<oid:sid>/review/save", methods=["POST"])
    @role_required("teacher")
    def submission_review_save(sid):
        """Save question decisions; completion does not itself publish to students."""
        db = get_db()
        submission = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
        if not submission:
            abort(404)
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (submission["lecture_id"],)).fetchone()
        own_course(lecture["course_id"])
        state = submission_review.save_submission_review(
            db, submission, request.form, f"{g.user['display_name']} 逐题批改", build_summary)
        if state["was_published"] or state["public_now"]:
            _refresh_weak_points(db, sid, submission["student_id"], update_student_weak_points)

        if (request.form.get("then") or "") == "report":
            operation = state["operation"]
            if operation and operation["status"] in ACTIVE_STATUSES:
                flash("批阅任务尚未完成，请稍后再完成人工复核并生成报告。")
                return redirect(url_for("submission_review", sid=sid))
            pending = db.execute(
                "SELECT COUNT(*) c FROM questions WHERE submission_id=? AND reviewed=0", (sid,)
            ).fetchone()["c"]
            if not state["total"] or pending:
                flash(f"生成批阅报告前需要人工审核每一道题，还有 {pending} 题未审核")
                return redirect(url_for("submission_review", sid=sid))
            return redirect(url_for("submission_report", sid=sid, generate=1))
        if state["reviewed"] and state["public_now"]:
            flash("批改已保存，学生可以查看")
        elif state["reviewed"]:
            flash("人工复核已完成，学生暂不可见；生成报告后可一键发布")
        else:
            flash("草稿已保存，全部题目完成人工复核后再完成复核。")
        return redirect(url_for("submission_review", sid=sid))

    @registry.route("/question/<int:qid>/reviewed", methods=["POST"])
    @role_required("teacher")
    def question_reviewed(qid):
        """Save the checked question and all visible edits in the same request."""
        db = get_db()
        question = db.execute(
            "SELECT q.id, s.id AS submission_id,s.lecture_id FROM questions q "
            "JOIN submissions s ON s.id=q.submission_id WHERE q.id=?", (qid,)).fetchone()
        if not question:
            abort(404)
        lecture = db.execute("SELECT course_id FROM lectures WHERE id=?",
                             (question["lecture_id"],)).fetchone()
        own_course(lecture["course_id"])
        result = submission_review.save_question_review(
            db, qid, question["submission_id"], request.get_json(silent=True) or {})
        log.info("复核保存 question=%s reviewed=%s verdict=%s",
                 qid, result["reviewed"], result["verdict"])
        return jsonify(result)
