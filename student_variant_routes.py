"""HTTP adapters for generating and saving practice variants from student notebook cards."""

import logging
import time

from flask import current_app, jsonify, render_template, request, url_for

from utilities import student_practice_attempts as attempt_store
from utilities import student_practice_error_analytics as error_analytics
from utilities import student_practice_errors as errors
from utilities import student_practice_grader as practice_grader
from utilities import student_practice_scheduler as practice_scheduler
from utilities import student_variant_related as related_service
from utilities import student_wrong_question_variants as variant_store
from utilities import variant_service

log = logging.getLogger("gradelogy.student_variants")

QUESTION_TYPE_OPTIONS = (
    ("grammar", "语法辨析"), ("word_bank", "选词填空"), ("cloze", "完形填空"),
    ("reading", "阅读练习"), ("zh_to_en", "中译英"), ("unknown", "题型待标注"),
)
SOURCE_OPTIONS = (
    ("homework", "作业错题"), ("bank", "题库收录"),
    ("school", "校内真题"), ("manual", "自主录题"),
)
PRACTICE_STATUS_OPTIONS = (
    ("", "全部"), ("not_started", "未开始"), ("pending", "批改中"),
    ("completed", "已完成"), ("uncertain", "待核对"), ("failed", "批改失败"),
)
_ERROR_CATEGORY_LABELS = {
    "unclassified": "待分类", "concept_gap": "概念不清",
    "misread": "审题偏差", "method": "方法不当",
    "calculation": "计算错误", "language": "语言问题",
    "careless": "粗心疏漏", "other": "其他",
}
ERROR_CATEGORY_OPTIONS = tuple(
    (category, _ERROR_CATEGORY_LABELS[category])
    for category in sorted(errors.ERROR_CATEGORIES - {"unclassified"}))
_PRACTICE_STATUSES = {option[0] for option in PRACTICE_STATUS_OPTIONS}
_SAFE_ATTEMPT_ERROR = "练习批改暂时不可用，请稍后重试"


def _positive_query_integer(value):
    if not value or not value.isascii() or not value.isdigit():
        return None
    try:
        number = int(value)
    except ValueError:
        return None
    return number if 0 < number <= 9223372036854775807 else None


def _private_json(payload, status=200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _events_by_attempt(db, student_id):
    return {
        event["attempt_id"]: event
        for event in errors.list_events(db, student_id)
    }


def _owned_event_for_attempt(db, student_id, attempt_id, events_by_attempt=None):
    if events_by_attempt is None:
        events_by_attempt = _events_by_attempt(db, student_id)
    candidate = events_by_attempt.get(attempt_id)
    if candidate is None:
        return None
    return errors.get_event(db, student_id, candidate["id"])


def register(registry, role_required, *, get_db, get_student_id, normalize_items,
             item_exists, selected_cards, ai_course, start_operation, finish_operation,
             submit_task=None):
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
        if config_error or not endpoint:
            return jsonify(ok=False, error=config_error or "AI 配置暂不可用"), 503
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
        subject = request.args.get("subject", "")
        question_type = request.args.get("question_type", "")
        source = request.args.get("source", "")
        practice_status = request.args.get("practice_status", "")
        practice_error_category = request.args.get("practice_error_category", "")
        practice_error_concept = request.args.get("practice_error_concept", "")
        raw_source_record_id = request.args.get("source_record_id") or None
        raw_variant_id = request.args.get("variant_id") or None
        mastery_status = request.args.get("mastery", "active") or "active"
        raw_page = request.args.get("page", "1")
        if len(subject) > 40:
            return "筛选参数无效", 400
        if question_type and question_type not in {option[0] for option in QUESTION_TYPE_OPTIONS}:
            return "筛选参数无效", 400
        if source and source not in {option[0] for option in SOURCE_OPTIONS}:
            return "筛选参数无效", 400
        if practice_status and practice_status not in _PRACTICE_STATUSES:
            return "筛选参数无效", 400
        if mastery_status not in ("active", "mastered", "all"):
            return "筛选参数无效", 400
        if (practice_error_category and
                practice_error_category not in errors.ERROR_CATEGORIES - {"unclassified"}):
            return "筛选参数无效", 400
        if len(practice_error_concept) > 120 or "\x00" in practice_error_concept:
            return "筛选参数无效", 400
        page = _positive_query_integer(raw_page)
        source_record_id = (None if raw_source_record_id is None else
                            _positive_query_integer(raw_source_record_id))
        variant_id = None if raw_variant_id is None else _positive_query_integer(raw_variant_id)
        if (page is None or (raw_source_record_id is not None and source_record_id is None)
                or (raw_variant_id is not None and variant_id is None)):
            return "筛选参数无效", 400

        now_ts = int(time.time())
        mastery_policy = {
            "mastery_enabled": bool(current_app.config.get(
                "STUDENT_PRACTICE_MASTERY_ENABLED", True)),
            "min_successes": int(current_app.config.get(
                "STUDENT_PRACTICE_MASTERY_MIN_SUCCESSES",
                practice_scheduler.MASTERY_MIN_SUCCESSES)),
            "min_days": int(current_app.config.get(
                "STUDENT_PRACTICE_MASTERY_MIN_DAYS", practice_scheduler.MASTERY_MIN_DAYS)),
            "mature_interval_days": float(current_app.config.get(
                "STUDENT_PRACTICE_MASTERY_INTERVAL_DAYS",
                practice_scheduler.MASTERED_INTERVAL_DAYS)),
        }
        query_mastery_status = mastery_status
        if not mastery_policy["mastery_enabled"] and mastery_status == "active":
            query_mastery_status = "all"
        result = variant_store.list_saved_variant_page(
            db, student_id, subject=subject, question_type=question_type,
            source_type=source, source_record_id=source_record_id,
            practice_status=practice_status,
            practice_error_category=practice_error_category,
            practice_error_concept=practice_error_concept,
            variant_id=variant_id, mastery_status=query_mastery_status, now=now_ts, page=page)
        questions = result["items"]
        latest_attempts = attempt_store.latest_attempt_summaries(
            db, student_id, [question["id"] for question in questions])
        events_by_attempt = _events_by_attempt(db, student_id)
        for question in questions:
            question["latest_attempt"] = latest_attempts.get(question["id"])
            question["practice_state_label"] = {
                "new": "待练习", "learning": "学习中", "review": "间隔复习",
                "mastered": "已掌握 · 维护复习", "lapsed": "需重新学习",
            }.get(question["practice_state"], "待练习")
            question["practice_due_label"] = practice_scheduler.flashcards.due_text(
                question["practice_due_at"], now_ts)
            question["practice_is_due"] = (
                question["practice_due_at"] is None or question["practice_due_at"] <= now_ts)
            latest_attempt = question["latest_attempt"]
            if latest_attempt is not None:
                latest_attempt["error_event"] = _owned_event_for_attempt(
                    db, student_id, latest_attempt["id"], events_by_attempt)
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
        filters = {
            "subject": subject,
            "question_type": question_type,
            "source": source,
            "source_record_id": source_record_id or "",
            "variant_id": variant_id or "",
            "mastery": mastery_status,
            "practice_status": practice_status,
            "practice_error_category": practice_error_category,
            "practice_error_concept": practice_error_concept,
            "active": bool(subject or question_type or source or source_record_id or variant_id
                            or mastery_status != "active"
                            or practice_status or practice_error_category
                            or practice_error_concept),
        }
        pagination = {
            "page": result["page"], "page_size": result["page_size"],
            "total": result["total"], "pages": result["pages"],
            "has_previous": result["page"] > 1,
            "has_next": result["page"] < result["pages"],
        }
        pending_error_events = errors.list_events(
            db, student_id, status="pending", subject=filters["subject"] or None,
            question_type=filters["question_type"] or None)
        confirmed_error_events = errors.list_recent_confirmed_events(db, student_id)
        practice_state_counts = practice_scheduler.state_counts(db, student_id, now_ts)
        if not mastery_policy["mastery_enabled"]:
            practice_state_counts["active"] = practice_state_counts["total"]
            practice_state_counts["faded"] = 0
        error_summary = error_analytics.summary(
            db, student_id, subject=filters["subject"],
            question_type=filters["question_type"])
        return render_template(
            "student_variant_bank.html", questions=questions,
            subjects=result["subjects"], question_type_options=QUESTION_TYPE_OPTIONS,
            source_options=SOURCE_OPTIONS,
            practice_status_options=PRACTICE_STATUS_OPTIONS,
            error_category_options=ERROR_CATEGORY_OPTIONS,
            pending_error_events=pending_error_events,
            confirmed_error_events=confirmed_error_events,
            practice_state_counts=practice_state_counts,
            practice_mastery_policy=mastery_policy,
            mastery_status_options=(
                ("active", "待练 / 到期维护"),
                ("mastered", "已掌握（含未到期维护）"),
                ("all", "全部题目"),
            ),
            error_summary=error_summary,
            filters=filters, pagination=pagination)

    @registry.route(
        "/student/practice-questions/<int:variant_id>/review", methods=["POST"])
    @role_required("student")
    def student_practice_variant_review(variant_id):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or set(payload) != {"rating"}:
            return _private_json({"ok": False, "error": "复习请求格式无效"}, 400)
        rating = payload.get("rating")
        if not isinstance(rating, str) or rating not in practice_scheduler.flashcards.RATINGS:
            return _private_json({"ok": False, "error": "复习评分无效"}, 400)
        db = get_db()
        student_id = get_student_id()
        mastery_policy = {
            "mastery_enabled": bool(current_app.config.get(
                "STUDENT_PRACTICE_MASTERY_ENABLED", True)),
            "min_successes": int(current_app.config.get(
                "STUDENT_PRACTICE_MASTERY_MIN_SUCCESSES",
                practice_scheduler.MASTERY_MIN_SUCCESSES)),
            "min_days": int(current_app.config.get(
                "STUDENT_PRACTICE_MASTERY_MIN_DAYS", practice_scheduler.MASTERY_MIN_DAYS)),
            "mature_interval_days": float(current_app.config.get(
                "STUDENT_PRACTICE_MASTERY_INTERVAL_DAYS",
                practice_scheduler.MASTERED_INTERVAL_DAYS)),
        }
        result = practice_scheduler.review_variant(
            db, student_id, variant_id, rating, int(time.time()),
            mastery_policy=mastery_policy)
        if result is None:
            return _private_json({"ok": False, "error": "个人练习题不存在或无权访问"}, 404)
        return _private_json({
            "ok": True,
            "state": result["state"],
            "due_at": result["due_at"],
            "interval_days": result["interval_days"],
            "reps": result["reps"],
            "lapses": result["lapses"],
            "success_days": result["success_days"],
            "reset_for_content_change": result["reset_for_content_change"],
        })

    @registry.route("/student/practice-questions/<int:variant_id>/attempts", methods=["POST"])
    @role_required("student")
    def student_variant_attempt_submit(variant_id):
        db = get_db()
        student_id = get_student_id()
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _private_json({"ok": False, "error": "请求格式无效"}, 400)
        idempotency_key = payload.get("idempotency_key")
        answer = payload.get("answer")
        if (not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 80
                or not idempotency_key.strip() or not isinstance(answer, str)
                or not answer.strip() or len(answer.strip()) > 8000):
            return _private_json({"ok": False, "error": "作答或请求标识无效"}, 400)

        variant = db.execute(
            "SELECT id,subject FROM student_variant_questions "
            "WHERE id=? AND student_id=? AND COALESCE(saved_at,'')<>''",
            (variant_id, student_id)).fetchone()
        if variant is None:
            return _private_json(
                {"ok": False, "error": "练习题不存在或无权访问"}, 404)
        if not callable(submit_task):
            return _private_json({"ok": False, "error": _SAFE_ATTEMPT_ERROR}, 503)
        course = db.execute(
            "SELECT c.id FROM courses c JOIN enrollments e ON e.course_id=c.id "
            "WHERE e.student_id=? ORDER BY CASE WHEN c.subject=? THEN 0 "
            "WHEN instr(c.subject,?)>0 OR instr(?,c.subject)>0 THEN 1 ELSE 2 END,c.id LIMIT 1",
            (student_id, variant["subject"] or "", variant["subject"] or "",
             variant["subject"] or "")).fetchone()
        course_id = course["id"] if course else None
        try:
            teacher_id, endpoint, config_error = ai_course(
                db, student_id,
                {"subject": variant["subject"] or "", "course_id": course_id})
        except Exception:
            log.warning("学生专属练习 AI 配置读取失败 variant=%s", variant_id)
            return _private_json({"ok": False, "error": _SAFE_ATTEMPT_ERROR}, 503)
        if config_error or not endpoint:
            return _private_json({"ok": False, "error": _SAFE_ATTEMPT_ERROR}, 503)
        try:
            api_url, api_key, model = endpoint
        except (TypeError, ValueError):
            return _private_json({"ok": False, "error": _SAFE_ATTEMPT_ERROR}, 503)
        if not all(isinstance(value, str) and value.strip()
                   for value in (api_url, api_key, model)):
            return _private_json({"ok": False, "error": _SAFE_ATTEMPT_ERROR}, 503)

        result = attempt_store.create_attempt(
            db, student_id, variant_id, idempotency_key, answer)
        outcome = result["outcome"]
        if outcome == "invalid":
            return _private_json({"ok": False, "error": "作答或请求标识无效"}, 400)
        if outcome == "not_found":
            return _private_json(
                {"ok": False, "error": "练习题不存在或无权访问"}, 404)
        if outcome == "conflict":
            return _private_json({"ok": False, "error": "请求标识已用于不同作答"}, 409)
        if outcome == "rate_limited":
            return _private_json({"ok": False, "error": "练习次数已达上限，请稍后再试"}, 429)

        attempt = result["attempt"]
        status_url = url_for("student_practice_attempt_status", attempt_id=attempt["id"])
        if outcome == "existing":
            return _private_json(
                {"ok": True, "attempt": attempt, "status_url": status_url})

        def runner(runner_db, operation):
            def fail(code="grading_unavailable"):
                attempt_store.mark_failed(runner_db, attempt["id"], code)
                finish_operation(operation, "failed", _SAFE_ATTEMPT_ERROR)

            try:
                if not attempt_store.mark_running(runner_db, attempt["id"]):
                    attempt_store.mark_failed(runner_db, attempt["id"],
                                              "grading_unavailable")
                    finish_operation(operation, "failed", _SAFE_ATTEMPT_ERROR)
                    return
                row = runner_db.execute(
                    "SELECT a.student_id,a.answer_text,v.title,v.question_type,v.stem,"
                    "v.answer,v.solution FROM student_variant_attempts a "
                    "JOIN student_variant_questions v ON v.id=a.variant_id "
                    "AND v.student_id=a.student_id AND COALESCE(v.saved_at,'')<>'' "
                    "WHERE a.id=? AND a.student_id=?",
                    (attempt["id"], student_id)).fetchone()
                if row is None:
                    fail("question_unavailable")
                    return
                grade, grade_error = practice_grader.grade_answer(
                    {field: row[field] or "" for field in
                     ("title", "question_type", "stem", "answer", "solution")},
                    row["answer_text"], api_url, api_key, model,
                    usage_hook=operation.get("usage_hook"))
                if grade_error or not isinstance(grade, dict):
                    fail()
                    return
                if not attempt_store.mark_completed(runner_db, attempt["id"], grade):
                    fail()
                    return
                try:
                    errors.create_candidate(runner_db, student_id, attempt["id"])
                except Exception as exc:
                    log.warning("学生练习错误候选写入失败 attempt=%s error_type=%s",
                                attempt["id"], type(exc).__name__)
                finish_operation(operation, "success", result={
                    "attempt_id": attempt["id"], "verdict": grade["verdict"]})
            except Exception as exc:
                log.warning("学生专属练习批改任务失败 attempt=%s error_type=%s",
                            attempt["id"], type(exc).__name__)
                try:
                    fail()
                except Exception:
                    log.warning("学生专属练习失败状态写入失败 attempt=%s", attempt["id"])
                    try:
                        finish_operation(operation, "failed", _SAFE_ATTEMPT_ERROR)
                    except Exception:
                        pass

        try:
            if not callable(submit_task):
                raise RuntimeError("task queue unavailable")
            operation, queue_error = submit_task(
                teacher_id, "student_practice_grade", model=model, runner=runner,
                course_id=course_id,
                resource_key=f"student-practice-attempt:{attempt['id']}",
                dedup_key=f"student-practice-attempt:{attempt['id']}")
        except Exception:
            log.warning("学生专属练习任务入队失败 attempt=%s", attempt["id"])
            attempt_store.mark_failed(db, attempt["id"], "queue_unavailable")
            return _private_json({"ok": False, "error": _SAFE_ATTEMPT_ERROR}, 503)
        if queue_error or operation is None:
            attempt_store.mark_failed(db, attempt["id"], "queue_unavailable")
            return _private_json({"ok": False, "error": _SAFE_ATTEMPT_ERROR}, 503)
        try:
            attempt_store.set_operation_id(db, attempt["id"], operation["id"])
        except Exception:
            log.warning("学生专属练习操作关联失败 attempt=%s", attempt["id"])
        latest = attempt_store.get_attempt(db, student_id, attempt["id"])
        return _private_json(
            {"ok": True, "attempt": latest or attempt, "status_url": status_url}, 202)

    @registry.route("/student/practice-attempts/<int:attempt_id>")
    @role_required("student")
    def student_practice_attempt_status(attempt_id):
        db = get_db()
        student_id = get_student_id()
        attempt = attempt_store.get_attempt(db, student_id, attempt_id)
        if attempt is None:
            return _private_json(
                {"ok": False, "error": "练习批改记录不存在或无权访问"}, 404)
        attempt["error_event"] = _owned_event_for_attempt(
            db, student_id, attempt_id)
        return _private_json({"ok": True, "attempt": attempt})

    @registry.route(
        "/student/practice-errors/<int:event_id>/review", methods=["POST"])
    @role_required("student")
    def student_practice_error_review(event_id):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _private_json({"ok": False, "error": "请求格式无效"}, 400)
        action = payload.get("action")
        category = payload.get("category")
        student_text = payload.get("student_text")
        if set(payload) - {"action", "category", "student_text"}:
            return _private_json({"ok": False, "error": "复核字段无效"}, 400)
        if action not in ("confirm", "dismiss"):
            return _private_json({"ok": False, "error": "复核操作无效"}, 400)
        if action == "confirm":
            if (not isinstance(category, str)
                    or category not in errors.ERROR_CATEGORIES
                    or category == "unclassified"):
                return _private_json({"ok": False, "error": "错误类别无效"}, 400)
            if student_text is not None and (
                    not isinstance(student_text, str) or len(student_text) > 500):
                return _private_json({"ok": False, "error": "补充说明无效"}, 400)
        elif "category" in payload or "student_text" in payload:
            return _private_json({"ok": False, "error": "复核字段无效"}, 400)

        db = get_db()
        student_id = get_student_id()
        existing = errors.get_event(db, student_id, event_id)
        if existing is None:
            return _private_json(
                {"ok": False, "error": "错误记录不存在或无权访问"}, 404)
        if (action == "confirm" and not existing["candidate_text"].strip()
                and not (student_text or "").strip()):
            return _private_json({"ok": False, "error": "请补充你确认的错因说明"}, 400)
        event = errors.review_event(
            db, student_id, event_id, action,
            category=category if action == "confirm" else None,
            student_text=student_text if action == "confirm" else None)
        if event is None:
            return _private_json(
                {"ok": False, "error": "错误记录不存在或无权访问"}, 404)
        return _private_json({"ok": True, "event": event})

    @registry.route("/student/practice-questions/<int:variant_id>/related")
    @role_required("student")
    def student_variant_related(variant_id):
        db = get_db()
        student_id = get_student_id()
        related = related_service.related_saved_variants(
            db, student_id, variant_id,
            make_url=lambda candidate_id, source_type, source_record_id: (
                url_for("student_practice_questions", source=source_type,
                        source_record_id=source_record_id) + f"#variant-{candidate_id}"),
        )
        if related is None:
            return jsonify(ok=False, error="练习题不存在或无权访问"), 404

        source_type = related["source_type"]
        source_record_id = related["source_record_id"]
        items = normalize_items([{"source_type": source_type, "id": source_record_id}])
        source_visible = bool(items and item_exists(db, student_id, items[0]))
        policy = {"version": "rules-v1", "granularity": "question",
                  "status": "source-unavailable"}
        similar_questions = []
        if source_visible:
            cards, error = selected_cards(student_id, items)
            if error or not cards:
                source_visible = False
            else:
                policy, similar_questions = related_service.related_system_questions(
                    db, source_type, cards[0],
                    make_url=lambda question_id, part_key="": url_for(
                        "student_bank_question", qid=question_id,
                        **({"part": part_key} if part_key else {})),
                )

        response = jsonify(
            ok=True,
            source_visible=source_visible,
            related_variants=related["related_variants"],
            similar_questions=similar_questions,
            policy=policy,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @registry.route("/student/practice-questions/<int:variant_id>/save", methods=["POST"])
    @role_required("student")
    def student_variant_question_save(variant_id):
        saved_at = variant_store.save_variant(
            get_db(), get_student_id(), variant_id)
        if not saved_at:
            return jsonify(ok=False, error="练习题不存在或无权访问"), 404
        return jsonify(ok=True, saved_at=saved_at)
