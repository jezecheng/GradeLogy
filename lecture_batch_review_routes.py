"""HTTP adapters for lecture-wide question review and adjudication."""

import json
import logging

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

from utilities import lecture_batch_review as batch_review_service

log = logging.getLogger("gradelogy.system")


def register(registry, role_required, *, get_db, own_course, scope_items, lecture_tags_by_key):
    @registry.route("/lecture/<oid:hid>/batch-review")
    @role_required("teacher")
    def lecture_batch_review(hid):
        """Show the class's responses grouped by current lecture question."""
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        course = own_course(lecture["course_id"])
        try:
            candidates = json.loads(lecture["scope_candidates"] or "[]")
            selected = json.loads(lecture["scope_selected"] or "[]")
        except (TypeError, ValueError):
            candidates, selected = [], []
        question_list = scope_items(candidates, selected) if selected else scope_items(candidates)
        if not question_list:
            flash("请先上传答案 PDF 并划定作业范围")
            return redirect(url_for("lecture_detail", hid=hid))
        graded_count = db.execute(
            "SELECT COUNT(DISTINCT s.id) FROM submissions s JOIN questions q ON q.submission_id=s.id "
            "WHERE s.lecture_id=?", (hid,)).fetchone()[0]
        if not graded_count:
            flash("还没有完成 AI 批阅的作业，无法进行批量复核")
            return redirect(url_for("lecture_detail", hid=hid))
        return render_template("batch_review.html", hw=lecture, course=course,
                               questions_list=question_list, n_graded=graded_count,
                               tag_by_key=lecture_tags_by_key(db, hid))

    @registry.route("/lecture/<oid:hid>/batch-review/question/<path:qno>")
    @role_required("teacher")
    def lecture_batch_review_question(hid, qno):
        """Return one question's class responses and review statistics."""
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            return {"ok": False, "error": "作业不存在"}, 404
        own_course(lecture["course_id"])
        try:
            candidates = json.loads(lecture["scope_candidates"] or "[]")
        except (TypeError, ValueError):
            candidates = []
        return {"ok": True, **batch_review_service.question_details(db, hid, qno, candidates)}

    @registry.route("/lecture/<oid:hid>/batch-review/confirm", methods=["POST"])
    @role_required("teacher")
    def lecture_batch_review_confirm(hid):
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            return {"ok": False, "error": "作业不存在"}, 404
        own_course(lecture["course_id"])
        payload = request.get_json(silent=True) or {}
        question_no = payload.get("question_no", "")
        if not question_no:
            return {"ok": False, "error": "缺少题号"}
        high_confidence_only = payload.get("high_confidence_only", False)
        threshold = float(payload.get("confidence_threshold", 0.8))
        affected = batch_review_service.confirm_question(
            db, hid, question_no, high_confidence_only, threshold)
        log.info("批量确认复核 lecture=%s question=%s affected=%s high_confidence_only=%s",
                 hid, question_no, affected, high_confidence_only)
        return {"ok": True, "affected": affected}

    @registry.route("/lecture/<oid:hid>/batch-review/update", methods=["POST"])
    @role_required("teacher")
    def lecture_batch_review_update(hid):
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            return {"ok": False, "error": "作业不存在"}, 404
        own_course(lecture["course_id"])
        payload = request.get_json(silent=True) or {}
        status_code, result = batch_review_service.update_verdict(
            db, hid, payload.get("question_no", ""), payload.get("verdict", ""),
            payload.get("mark_reviewed", False), payload.get("question_ids", []))
        if status_code == 200 and result.get("ok"):
            log.info("批量修改判定 lecture=%s question=%s verdict=%s affected=%s",
                     hid, payload.get("question_no"), payload.get("verdict", ""),
                     result["affected"])
        return jsonify(result), status_code
