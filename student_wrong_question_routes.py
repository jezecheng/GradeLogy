"""HTTP adapters for changing review state in the unified student notebook."""

from flask import abort, flash, jsonify, redirect, request, url_for

from utilities import student_wrong_question_state


def register(registry, role_required, *, get_db, get_student_id, payload,
             normalize_items, item_exists, question_id, get_note,
             sync_manual_status, undo_payload, note_key, note_payload,
             save_answer_image, owned_question, save_correction_image,
             ajax_request, format_display_time, response):
    dependencies = {
        "item_exists": item_exists,
        "question_id": question_id,
        "get_note": get_note,
        "sync_manual_status": sync_manual_status,
    }

    @registry.route("/student/wrong-questions/status", methods=["POST"])
    @role_required("student")
    def student_wrong_question_status():
        data = payload()
        items = normalize_items([{
            "source_type": data.get("source_type"),
            "id": data.get("record_id", data.get("id")),
        }])
        status = data.get("status")
        if not items or status not in student_wrong_question_state.VALID_STATUSES:
            return response(False, 400, error="错题或掌握状态无效")
        status_code, result = student_wrong_question_state.set_status(
            get_db(), get_student_id(), items[0], status, **dependencies)
        return response(status_code == 200, status_code, **result)

    @registry.route("/student/wrong-questions/batch-status", methods=["POST"])
    @role_required("student")
    def student_wrong_questions_batch_status():
        data = payload()
        items = normalize_items(data.get("items"))
        status = data.get("status")
        if not items or status not in student_wrong_question_state.VALID_STATUSES:
            return response(False, 400, error="错题列表或掌握状态无效")
        status_code, result = student_wrong_question_state.set_batch_status(
            get_db(), get_student_id(), items, status, **dependencies)
        return response(status_code == 200, status_code, **result)

    @registry.route("/student/wrong-questions/dismiss", methods=["POST"])
    @role_required("student")
    def student_wrong_questions_dismiss():
        data = payload()
        items = normalize_items(data.get("items"))
        action = data.get("action", "dismiss")
        if not items or action not in ("dismiss", "restore"):
            return response(False, 400, error="错题列表或操作无效")
        status_code, result = student_wrong_question_state.dismiss_items(
            get_db(), get_student_id(), items, action,
            item_exists=item_exists, undo_payload=undo_payload,
            sync_manual_status=sync_manual_status)
        return response(status_code == 200, status_code, **result)

    @registry.route("/student/wrong-questions/answer", methods=["POST"])
    @role_required("student")
    def student_wrong_question_answer():
        data = payload()
        items = normalize_items([{
            "source_type": data.get("source_type"),
            "id": data.get("record_id", data.get("id")),
        }])
        if not items:
            return jsonify(ok=False, error="错题参数无效"), 400
        status_code, result = student_wrong_question_state.save_answer_note(
            get_db(), get_student_id(), items[0], data, request.files.get("answer_image"),
            item_exists=item_exists, question_id=question_id, get_note=get_note,
            note_key=note_key, note_payload=note_payload, save_image=save_answer_image)
        return jsonify(ok=status_code == 200, **result), status_code

    @registry.route("/student/wrong-questions/review", methods=["POST"])
    @role_required("student")
    def student_question_review():
        """Compatibility form for homework question review state."""
        status = (request.form.get("status") or "").strip()
        question_id_value = request.form.get("question_id", type=int) or 0
        if status not in student_wrong_question_state.VALID_STATUSES:
            flash("复习状态不合法")
            return redirect(url_for("student_wrong_questions"))
        db = get_db()
        if not owned_question(db, question_id_value, get_student_id()):
            abort(404)
        student_wrong_question_state.set_homework_review(
            db, get_student_id(), question_id_value, status)
        flash({"open": "已标记为未掌握", "reviewed": "已标记为学习中",
               "mastered": "已标记为熟练掌握"}[status])
        args = {key: request.form.get(key) for key in
                ("course", "tags", "verdict", "review") if request.form.get(key)}
        return redirect(url_for("student_wrong_questions", **args))

    @registry.route("/student/question/<int:qid>/correction", methods=["POST"])
    @role_required("student")
    def student_question_correction_add(qid):
        db = get_db()
        student_id = get_student_id()
        if not owned_question(db, qid, student_id):
            if ajax_request():
                return jsonify(ok=False, error="找不到该题目或无权访问"), 404
            abort(404)
        content = (request.form.get("content") or "").strip()
        image_path = ""
        image_file = request.files.get("image")
        if image_file and image_file.filename:
            try:
                image_path = save_correction_image(image_file, student_id)
            except ValueError as exc:
                if ajax_request():
                    return jsonify(ok=False, error=str(exc)), 400
                flash(str(exc))
                return redirect(url_for("student_wrong_questions"))
        if not content and not image_path:
            if ajax_request():
                return jsonify(ok=False, error="请输入订正内容或上传订正图片"), 400
            flash("请输入订正内容或上传订正图片")
            return redirect(url_for("student_wrong_questions"))
        student_wrong_question_state.add_correction(db, student_id, qid, content, image_path)
        if ajax_request():
            return jsonify(ok=True, message="订正已保存")
        flash("订正已保存")
        return redirect(url_for("student_wrong_questions"))

    @registry.route("/student/question/<int:qid>/corrections")
    @role_required("student")
    def student_question_corrections(qid):
        db = get_db()
        student_id = get_student_id()
        if not owned_question(db, qid, student_id):
            return jsonify(ok=False, error="找不到该题目或无权访问"), 404
        corrections = []
        for row in student_wrong_question_state.list_corrections(db, student_id, qid):
            item = {"id": row["id"], "content": row["content"],
                    "created_at": format_display_time(row["created_at"], "legacy")}
            if row["image_path"]:
                item["image_url"] = url_for("uploaded_file", filename=row["image_path"])
            corrections.append(item)
        return jsonify(ok=True, corrections=corrections)

    @registry.route("/student/question/<int:qid>/mastered", methods=["POST"])
    @role_required("student")
    def student_question_mastered(qid):
        db = get_db()
        student_id = get_student_id()
        if not owned_question(db, qid, student_id):
            if ajax_request():
                return jsonify(ok=False, error="找不到该题目或无权访问"), 404
            abort(404)
        student_wrong_question_state.mark_homework_mastered(db, student_id, qid)
        if ajax_request():
            return jsonify(ok=True, message="已标记为已掌握")
        flash("已标记为已掌握")
        return redirect(url_for("student_wrong_questions"))
