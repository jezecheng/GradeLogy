"""HTTP adapters for the unified student wrong-question notebook."""

import json

from flask import abort, flash, jsonify, redirect, render_template, request, url_for

from utilities import student_question_parts as question_parts
from utilities import student_wrong_question_state
from utilities import student_wrong_question_similarity
from utilities import variant_service


def register(registry, role_required, *, get_db, get_student_id, payload,
             normalize_items, item_exists, question_id, get_note,
             sync_manual_status, undo_payload, note_key, note_payload,
             save_answer_image, owned_question, save_correction_image,
             ajax_request, format_display_time, response,
             wrong_questions_data, wrong_question_cards, selected_cards,
             paper_preview_context, current_time):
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

    @registry.route("/student/wrong-questions")
    @role_required("student")
    def student_wrong_questions():
        course_filter = request.args.get("course", type=int) or 0
        tag_filter = [tag.strip() for tag in (request.args.get("tags") or "").split(",")
                      if tag.strip()]
        verdict_filter = (request.args.get("verdict") or "").strip()
        review_filter = (request.args.get("review") or "").strip()
        source_filter = (request.args.get("source") or "all").strip()
        subject_filter = (request.args.get("subject") or "").strip()
        search = (request.args.get("q") or "").strip()
        if source_filter not in ("all", "homework", "bank", "school", "manual"):
            abort(400)
        if len(subject_filter) > 40 or len(search) > 200 or "\x00" in subject_filter + search:
            abort(400)
        student_id = get_student_id()
        by_course, courses, counts, filters, _ = wrong_questions_data(
            student_id, course_filter, tag_filter, verdict_filter, "")
        cards, counts, source_counts = wrong_question_cards(
            student_id, by_course, source_filter=source_filter, review_filter=review_filter,
            tag_filter=tag_filter, verdict_filter=verdict_filter,
            course_filter=course_filter, subject_filter=subject_filter, search=search)
        db = get_db()
        manual_courses = [dict(row) for row in db.execute(
            "SELECT DISTINCT c.id,c.name,c.subject FROM courses c JOIN enrollments e ON e.course_id=c.id "
            "WHERE e.student_id=? ORDER BY c.name", (student_id,))]
        subjects = {row[0] for row in db.execute(
            "SELECT DISTINCT c.subject FROM courses c JOIN enrollments e ON e.course_id=c.id "
            "WHERE e.student_id=?", (student_id,)) if row[0]}
        subjects.update(row[0] for row in db.execute(
            "SELECT DISTINCT p.subject FROM student_bank_question_reviews r "
            "JOIN system_bank_questions q ON q.id=r.question_id "
            "JOIN system_bank_papers p ON p.id=q.paper_id WHERE r.student_id=?",
            (student_id,)) if row[0])
        subjects.update(row[0] for row in db.execute(
            "SELECT DISTINCT q.subject FROM student_manual_wrong_questions q "
            "LEFT JOIN enrollments e ON e.course_id=q.course_id AND e.student_id=q.student_id "
            "WHERE q.student_id=? AND q.dismissed=0 "
            "AND (q.course_id IS NULL OR e.student_id=q.student_id)",
            (student_id,)) if row[0])
        return render_template(
            "student_wrong_questions.html", by_course=by_course, notebook_cards=cards,
            courses=courses, counts=counts, filters=filters,
            tag_filter=tag_filter, verdict_filter=verdict_filter,
            review_filter=review_filter, source_filter=source_filter,
            source_counts=source_counts, subject_filter=subject_filter, search=search,
            subjects=sorted(subjects), manual_courses=manual_courses)

    @registry.route("/student/wrong-questions/print")
    @role_required("student")
    def student_wrong_questions_print():
        """Render the printable view or the selected-card practice-paper preview."""
        course_filter = request.args.get("course", type=int) or 0
        tag_filter = [tag.strip() for tag in (request.args.get("tags") or "").split(",")
                      if tag.strip()]
        verdict_filter = (request.args.get("verdict") or "").strip()
        review_filter = (request.args.get("review") or "").strip()
        compose_mode = any(key in request.args for key in
                           ("items", "include_answers", "answer_pos", "columns", "answer_space"))
        student_id = get_student_id()
        if compose_mode:
            if request.args.get("items"):
                try:
                    raw_items = json.loads(request.args["items"])
                except (TypeError, ValueError):
                    raw_items = None
                items = normalize_items(raw_items)
                if not items:
                    flash("请至少选择 1 道错题后再组卷")
                    return redirect(url_for("student_wrong_questions"))
                questions, error = selected_cards(student_id, items)
                if error:
                    abort(404, description=error)
            else:
                by_course, _, _, _, _ = wrong_questions_data(
                    student_id, course_filter, tag_filter, verdict_filter, review_filter)
                questions, _, _ = wrong_question_cards(
                    student_id, by_course, source_filter="homework", review_filter=review_filter,
                    tag_filter=tag_filter, verdict_filter=verdict_filter,
                    course_filter=course_filter)
                questions = [{**question, "image_url": ""} for question in questions]
            if not questions:
                flash("当前筛选条件下暂无题目可组卷")
                return redirect(url_for("student_wrong_questions"))
            context, error = paper_preview_context(questions, request.args)
            if error:
                abort(400, description=error)
            return render_template("wrong_questions_print.html", **context)

        by_course, _, _, filters, course_name = wrong_questions_data(
            student_id, course_filter, tag_filter, verdict_filter, review_filter,
            include_source=False)
        total_count = sum(course["count"] for course in by_course)
        if not by_course:
            flash("当前筛选条件下暂无错题可导出")
            return redirect(url_for("student_wrong_questions", **filters))
        return render_template(
            "wrong_questions_print.html", by_course=by_course, filters=filters,
            tag_filter=tag_filter, verdict_filter=verdict_filter,
            review_filter=review_filter, course_name=course_name,
            total_count=total_count,
            export_time=current_time().strftime("%Y-%m-%d %H:%M"))

    @registry.route("/student/wrong-question/<source_type>/<int:record_id>")
    @role_required("student")
    def student_wrong_question_detail(source_type, record_id):
        """Render a source-authorized notebook detail and its private corrections."""
        db = get_db()
        student_id = get_student_id()
        items = normalize_items([{"source_type": source_type, "id": record_id}])
        if not items or not item_exists(db, student_id, items[0]):
            abort(404)
        questions, error = selected_cards(student_id, items)
        if error or not questions:
            abort(404)
        question = questions[0]
        variants_enabled = variant_service.supports_subject(question.get("subject"))
        question["assistant_url"] = url_for(
            "student_wrong_question_detail", source_type=source_type, record_id=record_id)
        corrections = []
        if source_type == "homework":
            corrections = [dict(row) for row in db.execute(
                "SELECT id,content,image_path,created_at FROM question_corrections "
                "WHERE student_id=? AND question_id=? ORDER BY created_at DESC",
                (student_id, record_id))]
            for correction in corrections:
                if correction["image_path"]:
                    correction["image_url"] = url_for(
                        "uploaded_file", filename=correction["image_path"])
        return render_template(
            "student_wrong_question_detail.html", question=question,
            variants_enabled=variants_enabled, corrections=corrections,
            correction_endpoint=(url_for("student_question_correction_add", qid=record_id)
                                if source_type == "homework" else ""))

    @registry.route("/student/wrong-question/manual/<int:record_id>/parts/flag", methods=["POST"])
    @role_required("student")
    def student_wrong_question_part_flag(record_id):
        """标记母题下某个小问「有问题/没问题/已掌握」，只用于自主录题的母题结构。"""
        db, student_id = get_db(), get_student_id()
        row = db.execute(
            "SELECT subquestions_json FROM student_manual_wrong_questions "
            "WHERE id=? AND student_id=? AND dismissed=0", (record_id, student_id)).fetchone()
        if not row:
            abort(404)
        parts, changed = question_parts.set_part_flag(
            question_parts.parse_parts(row["subquestions_json"]),
            (request.form.get("part_key") or "").strip(),
            (request.form.get("flag") or "").strip())
        if changed:
            db.execute(
                "UPDATE student_manual_wrong_questions SET subquestions_json=?,"
                "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                (question_parts.dump_parts(parts), record_id, student_id))
            db.commit()
        return redirect(url_for("student_wrong_question_detail", source_type="manual",
                                record_id=record_id) + "#wq-parts")

    @registry.route("/student/wrong-question/<source_type>/<int:record_id>/similar")
    @role_required("student")
    def student_wrong_question_similar(source_type, record_id):
        """Recommend visible system-bank questions from an authorized notebook card."""
        db = get_db()
        student_id = get_student_id()
        items = normalize_items([{"source_type": source_type, "id": record_id}])
        if not items or not item_exists(db, student_id, items[0]):
            abort(404)
        questions, error = selected_cards(student_id, items)
        if error or not questions:
            abort(404)
        policy, matches = student_wrong_question_similarity.find_similar(
            db, source_type, questions[0],
            make_url=lambda question_id, part_key="": url_for(
                "student_bank_question", qid=question_id,
                **({"part": part_key} if part_key else {})))
        return jsonify(ok=True, policy=policy, matches=matches)

    @registry.route("/student/paper-compose", methods=["GET", "POST"])
    @role_required("student")
    def student_paper_compose():
        """Validate visible source cards and render the in-memory paper layout form."""
        if request.method == "GET":
            flash("请至少选择 1 道错题后再组卷")
            return redirect(url_for("student_wrong_questions"))
        data = payload()
        items = normalize_items(data.get("items"))
        if not items:
            flash("请至少选择 1 道错题后再组卷")
            return redirect(url_for("student_wrong_questions"))
        questions, error = selected_cards(get_student_id(), items)
        if error:
            return response(False, 404, error=error)
        today = current_time().strftime("%Y-%m-%d")
        return render_template(
            "student_paper_compose.html", questions=questions, items=items,
            items_json=json.dumps(items, ensure_ascii=False),
            default_title=f"错题巩固练习卷 · {today}", today=today)

    @registry.route("/student/paper-compose/preview", methods=["POST"])
    @role_required("student")
    def student_paper_compose_preview():
        data = payload()
        items = normalize_items(data.get("items"))
        if not items:
            flash("请至少选择 1 道错题后再组卷")
            return redirect(url_for("student_wrong_questions"))
        questions, error = selected_cards(get_student_id(), items)
        if error:
            return response(False, 404, error=error)
        context, error = paper_preview_context(questions, data)
        if error:
            abort(400, description=error)
        return render_template("wrong_questions_print.html", **context)
