"""HTTP adapters for generating and saving practice variants from student notebook cards."""

import logging

from flask import jsonify, render_template, request, url_for

from utilities import student_wrong_question_variants as variant_store
from utilities import variant_service

log = logging.getLogger("gradelogy.student_variants")


def register(registry, role_required, *, get_db, get_student_id, normalize_items,
             item_exists, selected_cards, ai_course, start_operation, finish_operation):
    @registry.route("/student/wrong-question/<source_type>/<int:record_id>/variants", methods=["POST"])
    @role_required("student")
    def student_wrong_question_variants(source_type, record_id):
        db = get_db()
        student_id = get_student_id()
        items = normalize_items([{"source_type": source_type, "id": record_id}])
        if not items or not item_exists(db, student_id, items[0]):
            return jsonify(ok=False, error="题目不存在或无权访问"), 404
        questions, error = selected_cards(student_id, items)
        if error or not questions:
            return jsonify(ok=False, error=error or "题目当前不可见"), 404
        question = questions[0]
        if not variant_service.supports_subject(question.get("subject")):
            return jsonify(ok=False, error="错题变式题目前仅开放英语学科"), 403
        raw_options = request.get_data(cache=True)
        generation_options = request.get_json(silent=True)
        if raw_options.strip() and generation_options is None:
            return jsonify(ok=False, error="变式题设置必须是有效的 JSON 对象"), 400
        options, options_error = variant_service.normalize_variant_options(
            generation_options)
        if options_error:
            return jsonify(ok=False, error=options_error), 400
        if len(question.get("target_parts") or []) > 12:
            return jsonify(ok=False, error="一次最多为 12 个已选小问生成变式，请缩小选择范围"), 400
        teacher_id, endpoint, config_error = ai_course(db, student_id, question)
        if config_error:
            return jsonify(ok=False, error=config_error), 503
        if not variant_store.reserve_request(
                db, student_id, source_type, record_id):
            return jsonify(ok=False, error="变式题生成次数已达上限，请稍后再试"), 429

        api_url, api_key, model = endpoint
        operation = start_operation(
            teacher_id, "student_variants", model,
            course_id=question.get("course_id") or None,
            resource_key=f"wrong-question:{source_type}:{record_id}")
        try:
            variants, generation_error = variant_service.generate_variant_questions(
                (question.get("target_stem") if "target_stem" in question else question["stem"]),
                question.get("target_tags") if "target_tags" in question else question.get("tags") or [],
                question.get("subject") or "学科", api_url, api_key, model,
                usage_hook=operation.get("usage_hook"),
                selected_parts=question.get("target_parts"),
                mother_context=question.get("mother_context"), **options)
        except Exception as exc:
            log.exception("学生错题变式生成异常 student=%s source=%s id=%s",
                          student_id, source_type, record_id)
            finish_operation(operation, "failed", str(exc))
            return jsonify(ok=False, error="变式题生成暂时失败，请稍后重试"), 502
        if generation_error:
            finish_operation(operation, "failed", generation_error)
            return jsonify(ok=False, error=generation_error), 502
        stored = variant_store.save_generated_variants(
            db, student_id, source_type, record_id, "英语", model, variants,
            target_tags=(question.get("target_tags") if "target_tags" in question
                         else question.get("tags") or []),
            selected_parts=question.get("target_parts") or [])
        finish_operation(operation, "success", result={"variant_count": len(stored)})
        return jsonify(ok=True, variants=stored, count=len(stored))

    @registry.route("/student/practice-questions")
    @role_required("student")
    def student_practice_questions():
        db = get_db()
        student_id = get_student_id()
        questions = variant_store.list_saved_variants(db, student_id)
        source_labels = {"homework": "作业错题", "bank": "题库收录",
                         "school": "校内真题", "manual": "自主录题"}
        source_urls = {}
        for question in questions:
            source_type = question.get("source_type")
            record_id = question.get("source_record_id")
            question["source_label"] = source_labels.get(source_type, "原题")
            question["source_url"] = ""
            if source_type not in source_labels or not record_id:
                continue
            key = (source_type, record_id)
            if key not in source_urls:
                items = normalize_items([{"source_type": source_type, "id": record_id}])
                source_urls[key] = (url_for(
                    "student_wrong_question_detail", source_type=source_type,
                    record_id=record_id) if items and item_exists(db, student_id, items[0]) else "")
            question["source_url"] = source_urls[key]
        return render_template("student_variant_bank.html", questions=questions)

    @registry.route("/student/practice-questions/<int:variant_id>/save", methods=["POST"])
    @role_required("student")
    def student_variant_question_save(variant_id):
        saved_at = variant_store.save_variant(
            get_db(), get_student_id(), variant_id)
        if not saved_at:
            return jsonify(ok=False, error="练习题不存在或无权访问"), 404
        return jsonify(ok=True, saved_at=saved_at)
