"""Teacher HTTP adapters for lecture tag generation and job polling."""

import json

from flask import abort, flash, jsonify, redirect, request, url_for


def register(registry, role_required, *, get_db, own_course, generate_question_tags):
    @registry.route("/lecture/<oid:hid>/tags/generate", methods=["POST"])
    @role_required("teacher")
    def lecture_tags_generate(hid):
        """Queue tag generation for the currently selected question snapshot."""
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        try:
            keys = json.loads(lecture["scope_selected"] or "[]")
        except (TypeError, ValueError):
            keys = []
        if not keys:
            flash("请先在「作业范围」勾选并保存本讲题目，再生成知识点标签。")
            return redirect(url_for("lecture_detail", hid=hid))
        count, error = generate_question_tags(lecture, keys)
        if error:
            flash(f"知识点标签未生成：{error}")
        elif count is None:
            flash("知识点标签已加入后台队列，可离开当前页面。")
        else:
            flash(f"已重新生成 {count} 个知识点标签")
        return redirect(url_for("lecture_detail", hid=hid))

    @registry.route("/lecture/<oid:hid>/tags/status")
    @role_required("teacher")
    def lecture_tags_status(hid):
        """Return the selected lecture's latest tag-task status for client polling."""
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        operation_id = request.args.get("operation_id", type=int)
        if not operation_id:
            return jsonify(ok=False, error="缺少 operation_id"), 400
        operation = db.execute(
            "SELECT id,status,error FROM ai_operations WHERE id=? AND lecture_id=? "
            "AND operation_type='question_tagging'", (operation_id, hid)).fetchone()
        if not operation:
            abort(404)
        response = jsonify(ok=True, status=operation["status"], error=operation["error"] or "")
        response.headers["Cache-Control"] = "no-store"
        return response
