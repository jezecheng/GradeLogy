"""HTTP adapters for manual lecture-question tag and difficulty edits."""

import json

from flask import abort, flash, jsonify, redirect, request, url_for

from utilities import lecture_assessments


def _candidates(value):
    try:
        result = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return result if isinstance(result, list) else []


def register(registry, role_required, *, get_db, own_course, scope_items,
             replace_question_tags, analysis_lock):
    @registry.route("/lecture/<oid:hid>/tags/save", methods=["POST"])
    @role_required("teacher")
    def lecture_tag_save(hid):
        """Replace all knowledge tags for one question from the lecture form."""
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        result = lecture_assessments.save_question_tags(
            db, hid, _candidates(lecture["scope_candidates"]),
            (request.form.get("question_key") or "").strip(),
            request.form.get("question_no"), request.form.get("tags"),
            scope_items, replace_question_tags)
        if result.get("error") == "question_missing":
            flash("题目不在当前题目清单中，请刷新页面后重试。")
        elif result.get("error"):
            flash(f"标签未保存：{result['error']}")
        else:
            saved = result["saved"]
            question_no = result["question_no"]
            flash(f"第 {question_no} 题已保存 {len(saved)} 个知识点标签"
                  if saved else f"第 {question_no} 题的标签已清空")
        return redirect(url_for("lecture_detail", hid=hid) + "#scope")

    @registry.route("/lecture/<oid:hid>/difficulty/save", methods=["POST"])
    @role_required("teacher")
    def lecture_difficulty_save(hid):
        """Manually set or restore a question's AI difficulty assessment."""
        db = get_db()
        lecture = db.execute("SELECT * FROM lectures WHERE id=?", (hid,)).fetchone()
        if not lecture:
            abort(404)
        own_course(lecture["course_id"])
        question_key = (request.form.get("question_key") or "").strip()
        raw_value = (request.form.get("difficulty") or "").strip()
        result, error = lecture_assessments.save_manual_difficulty(
            db, hid, _candidates(lecture["scope_candidates"]), question_key, raw_value,
            scope_items, analysis_lock)
        if error == "question_missing":
            abort(404)
        if error:
            return jsonify(ok=False, error="难度必须为 1 至 5 星，每半星一个档位。"), 400
        response = jsonify(ok=True, **result)
        response.headers["Cache-Control"] = "no-store"
        return response
