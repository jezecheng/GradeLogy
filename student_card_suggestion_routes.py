"""Teacher-configured AI card suggestions from a student's visible wrong question."""

import hashlib
import json
import logging
import secrets
import time

from flask import jsonify, request, session

from utilities import card_suggestions, flashcards as flashcard_utils

log = logging.getLogger("gradelogy.system")


def register(registry, role_required, *, get_db, get_student_id, payload,
             normalize_items, item_exists, selected_cards, ai_course,
             personal_decks, ensure_personal_deck, can_access_card,
             start_operation, finish_operation):
    def suggestion_decks(db, student_id):
        return [{"id": row["id"], "name": row["name"], "card_count": row["card_count"]}
                for row in personal_decks(db, student_id)]

    @registry.route("/student/wrong-question/<source_type>/<int:record_id>/card-suggestions", methods=["POST"])
    @role_required("student")
    def student_wrong_question_card_suggestions(source_type, record_id):
        """Stage 1: compare visible cards and create a short-lived, session-bound result."""
        student_id = get_student_id()
        db = get_db()
        items = normalize_items([{"source_type": source_type, "id": record_id}])
        if not items or not item_exists(db, student_id, items[0]):
            return jsonify(ok=False, error="题目不存在或无权访问"), 404
        questions, error = selected_cards(student_id, items)
        if error or not questions:
            return jsonify(ok=False, error=error or "题目当前不可见"), 404
        question = questions[0]
        if len(question.get("target_parts") or []) > card_suggestions.MAX_PROMPT_PARTS:
            return jsonify(ok=False, error="一次最多为 12 个已选小问生成卡片建议，请缩小选择范围"), 400
        decks = suggestion_decks(db, student_id)
        default_deck_id = decks[0]["id"] if decks else 0
        note = question.get("answer_note") or {}
        if not question.get("has_answer_note"):
            return jsonify(ok=False, error="请先补录当时的答案，再生成建卡建议", need_answer=True), 400
        if question.get("figure_complexity") == "complex":
            return jsonify(ok=True, matches=[], decks=decks, default_deck_id=default_deck_id,
                           notice="这道题图形较复杂，暂不支持自动建卡；答案已保存")

        matches, catalog_fingerprint = card_suggestions.match_system_cards(
            db, student_id, question.get("subject"),
            (question.get("target_tags") if "target_tags" in question
             else question.get("tags") or []),
            (question.get("target_stem") if "target_stem" in question
             else question.get("stem") or ""),
            (question.get("target_answer") if "target_answer" in question
             else question.get("answer") or ""),
            include_catalog_fingerprint=True)
        teacher_id, endpoint, config_error = ai_course(db, student_id, question)
        if config_error:
            return jsonify(ok=True, matches=matches, decks=decks,
                           default_deck_id=default_deck_id, local_only=True,
                           notice=f"{config_error}；以下仅为本地召回，未做 AI 语义判重，不能生成缺口卡")

        db.execute("BEGIN IMMEDIATE")
        per_question = db.execute(
            "SELECT COUNT(*) FROM student_card_suggestion_requests WHERE student_id=? "
            "AND source_type=? AND record_id=? AND created_at>=datetime('now','-1 hour')",
            (student_id, source_type, record_id)).fetchone()[0]
        per_day = db.execute(
            "SELECT COUNT(*) FROM student_card_suggestion_requests WHERE student_id=? "
            "AND created_at>=datetime('now','-1 day')", (student_id,)).fetchone()[0]
        if per_question >= 3 or per_day >= 10:
            db.rollback()
            return jsonify(ok=False, matches=matches, decks=decks,
                           default_deck_id=default_deck_id,
                           error="建卡建议生成次数已达上限，请稍后再试"), 429
        db.execute("DELETE FROM student_card_suggestion_requests WHERE created_at<datetime('now','-30 days')")
        db.execute("INSERT INTO student_card_suggestion_requests(student_id,source_type,record_id) "
                   "VALUES(?,?,?)", (student_id, source_type, record_id))
        db.commit()

        api_url, api_key, model = endpoint
        operation = start_operation(
            teacher_id, "student_card_semantic_dedup", model,
            course_id=question.get("course_id") or None,
            resource_key=f"wrong-question:{source_type}:{record_id}")
        try:
            classified, uncovered_points, match_error = card_suggestions.judge_system_card_matches(
                question, note, matches, api_url, api_key, model,
                usage_hook=operation.get("usage_hook"))
        except Exception as exc:
            log.exception("学生错题系统卡语义查重异常 student=%s source=%s id=%s",
                          student_id, source_type, record_id)
            finish_operation(operation, "failed", str(exc))
            return jsonify(ok=False, matches=matches, decks=decks,
                           default_deck_id=default_deck_id,
                           error="系统卡语义查重暂时失败，请稍后重试"), 502
        if match_error:
            finish_operation(operation, "failed", match_error)
            return jsonify(ok=False, matches=matches, decks=decks,
                           default_deck_id=default_deck_id, error=match_error), 502

        fully_covered = bool(not uncovered_points and any(
            match.get("ai_confirmed") for match in classified))
        if not fully_covered and not uncovered_points:
            uncovered_points = ["当前错题的核心知识点与对应错因提醒"]
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        session_id = str(session.get("sid") or "")
        if not session_id:
            finish_operation(operation, "failed", "会话标识缺失")
            return jsonify(ok=False, error="登录会话已失效，请刷新页面后重试"), 401
        now_ts = int(time.time())
        decisions = {
            "matches": [{key: match.get(key) for key in (
                "card_id", "ai_coverage", "ai_confidence", "ai_confirmed")}
                for match in classified],
            "uncovered_points": uncovered_points,
            "fully_covered": fully_covered,
        }
        db.execute("DELETE FROM student_card_suggestion_stages WHERE expires_at<=?", (now_ts,))
        db.execute(
            "INSERT INTO student_card_suggestion_stages(token_hash,student_id,session_id,source_type,"
            "record_id,input_hash,candidate_hash,decisions_json,created_at,expires_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (token_hash, student_id, session_id, source_type, record_id,
             card_suggestions.question_fingerprint(question, note), catalog_fingerprint,
             json.dumps(decisions, ensure_ascii=False), now_ts, now_ts + 900))
        db.commit()
        finish_operation(operation, "success", result={
            "match_count": len(classified), "uncovered_count": len(uncovered_points),
            "fully_covered": fully_covered})
        return jsonify(ok=True, stage_token=token, matches=classified,
                       uncovered_points=uncovered_points, fully_covered=fully_covered,
                       decks=decks, default_deck_id=default_deck_id)

    @registry.route("/student/wrong-question/<source_type>/<int:record_id>/card-suggestions/generate",
                    methods=["POST"])
    @role_required("student")
    def student_wrong_question_card_suggestion_generate(source_type, record_id):
        """Stage 2: verify and consume the fresh catalog/input snapshot before generating gaps."""
        student_id = get_student_id()
        db = get_db()
        items = normalize_items([{"source_type": source_type, "id": record_id}])
        if not items or not item_exists(db, student_id, items[0]):
            return jsonify(ok=False, error="题目不存在或无权访问"), 404
        questions, error = selected_cards(student_id, items)
        if error or not questions:
            return jsonify(ok=False, error=error or "题目当前不可见"), 404
        question = questions[0]
        note = question.get("answer_note") or {}
        if not question.get("has_answer_note"):
            return jsonify(ok=False, error="请先补录当时的答案，再生成建卡建议", need_answer=True), 400
        if question.get("figure_complexity") == "complex":
            return jsonify(ok=False, error="这道题图形较复杂，暂不支持自动建卡"), 400
        data = payload()
        token = data.get("stage_token")
        if not isinstance(token, str) or not token or len(token) > 128:
            return jsonify(ok=False, error="查重结果无效，请重新查重"), 400
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        teacher_id, endpoint, config_error = ai_course(db, student_id, question)
        if config_error:
            return jsonify(ok=False, error=config_error), 503

        db.execute("BEGIN IMMEDIATE")
        stage = db.execute("SELECT * FROM student_card_suggestion_stages WHERE token_hash=?",
                           (token_hash,)).fetchone()
        now_ts = int(time.time())
        if (not stage or stage["student_id"] != student_id
                or stage["session_id"] != str(session.get("sid") or "")
                or stage["source_type"] != source_type or stage["record_id"] != record_id
                or stage["expires_at"] <= now_ts):
            db.rollback()
            return jsonify(ok=False, error="查重结果已失效或不属于当前会话，请重新查重"), 409
        if stage["input_hash"] != card_suggestions.question_fingerprint(question, note):
            db.execute("DELETE FROM student_card_suggestion_stages WHERE token_hash=?", (token_hash,))
            db.commit()
            return jsonify(ok=False, error="错题或答案已变化，请重新查重后再生成"), 409
        current_candidates, catalog_fingerprint = card_suggestions.match_system_cards(
            db, student_id, question.get("subject"), question.get("tags") or [],
            question.get("stem") or "", question.get("answer") or "",
            include_catalog_fingerprint=True)
        if stage["candidate_hash"] != catalog_fingerprint:
            db.execute("DELETE FROM student_card_suggestion_stages WHERE token_hash=?", (token_hash,))
            db.commit()
            return jsonify(ok=False, error="可用系统卡已更新，请重新查重，避免沿用过期覆盖结论"), 409
        try:
            decisions = json.loads(stage["decisions_json"])
        except (TypeError, ValueError):
            decisions = None
        if (not isinstance(decisions, dict) or not isinstance(decisions.get("matches"), list)
                or not isinstance(decisions.get("uncovered_points"), list)):
            db.execute("DELETE FROM student_card_suggestion_stages WHERE token_hash=?", (token_hash,))
            db.commit()
            return jsonify(ok=False, error="查重结果格式无效，请重新查重"), 409
        if decisions.get("fully_covered") and not decisions["uncovered_points"]:
            db.rollback()
            return jsonify(ok=False, error="已有系统卡完整覆盖本题，无需生成重复卡片"), 409
        by_id = {candidate["card_id"]: candidate for candidate in current_candidates}
        classified = []
        for decision in decisions["matches"]:
            card_id = decision.get("card_id") if isinstance(decision, dict) else None
            if (not isinstance(card_id, int) or isinstance(card_id, bool) or card_id not in by_id):
                db.rollback()
                return jsonify(ok=False, error="查重候选已失效，请重新查重"), 409
            match = dict(by_id[card_id])
            match.update(ai_coverage=decision.get("ai_coverage"),
                         ai_confidence=decision.get("ai_confidence"),
                         ai_reason=decision.get("ai_reason"),
                         ai_confirmed=bool(decision.get("ai_confirmed")))
            classified.append(match)
        uncovered_points = decisions["uncovered_points"]
        db.execute("DELETE FROM student_card_suggestion_stages WHERE token_hash=?", (token_hash,))
        db.commit()

        api_url, api_key, model = endpoint
        operation = start_operation(
            teacher_id, "student_card_suggestions", model,
            course_id=question.get("course_id") or None,
            resource_key=f"wrong-question:{source_type}:{record_id}")
        try:
            cards, generation_error = card_suggestions.generate_card_suggestions(
                question, note, classified, api_url, api_key, model,
                usage_hook=operation.get("usage_hook"), uncovered_points=uncovered_points)
        except Exception as exc:
            log.exception("学生错题缺口建卡生成异常 student=%s source=%s id=%s",
                          student_id, source_type, record_id)
            finish_operation(operation, "failed", str(exc))
            return jsonify(ok=False, error="建卡建议生成暂时失败，请重新查重后重试"), 502
        if generation_error:
            finish_operation(operation, "failed", generation_error)
            return jsonify(ok=False, error=generation_error), 502
        finish_operation(operation, "success", result={
            "card_count": len(cards), "match_count": len(classified),
            "uncovered_count": len(uncovered_points)})
        return jsonify(ok=True, cards=cards)

    @registry.route("/student/wrong-question/<source_type>/<int:record_id>/card-suggestions/adopt",
                    methods=["POST"])
    @role_required("student")
    def student_wrong_question_card_suggestion_adopt(source_type, record_id):
        student_id = get_student_id()
        db = get_db()
        items = normalize_items([{"source_type": source_type, "id": record_id}])
        if not items or not item_exists(db, student_id, items[0]):
            return jsonify(ok=False, error="题目不存在或无权访问"), 404
        questions, error = selected_cards(student_id, items)
        if error or not questions:
            return jsonify(ok=False, error=error or "题目当前不可见"), 404
        question = questions[0]
        data = payload()
        try:
            deck_id = int(data.get("deck_id") or 0)
        except (TypeError, ValueError):
            return jsonify(ok=False, error="卡组参数无效"), 400
        if deck_id:
            deck = db.execute(
                "SELECT * FROM flashcard_decks WHERE id=? AND scope='personal' AND owner_id=?",
                (deck_id, student_id)).fetchone()
            if not deck:
                return jsonify(ok=False, error="卡组不存在或无权访问"), 403
        else:
            deck = ensure_personal_deck(db, student_id, "错题卡片",
                                        subject=question.get("subject") or "")
            deck_id = deck["id"]

        system_card_id = data.get("system_card_id")
        if system_card_id:
            try:
                system_card_id = int(system_card_id)
            except (TypeError, ValueError):
                return jsonify(ok=False, error="系统卡片参数无效"), 400
            if not can_access_card(db, student_id, system_card_id):
                return jsonify(ok=False, error="系统卡片不存在或无权访问"), 404
            row = db.execute(
                "SELECT c.front_html, c.back_html, COALESCE(n.tags,'') AS tags FROM flashcards c "
                "LEFT JOIN flashcard_notes n ON n.id=c.note_id WHERE c.id=?", (system_card_id,)).fetchone()
            if not row:
                return jsonify(ok=False, error="系统卡片已不存在"), 404
            front, back, tags, source = row["front_html"], row["back_html"], row["tags"], "system"
        else:
            front = str(data.get("front") or "").strip()[:flashcard_utils.MAX_FRONT_CHARS]
            back = str(data.get("back") or "").strip()[:flashcard_utils.MAX_BACK_CHARS]
            tags = card_suggestions.normalize_tags(data.get("tags") or "")
            source = "manual"
        front_html, back_html = flashcard_utils.sanitize_html(front), flashcard_utils.sanitize_html(back)
        if (not flashcard_utils.plain_text(front_html, 0)
                or not flashcard_utils.plain_text(back_html, 0)):
            return jsonify(ok=False, error="卡片正面和背面都不能为空"), 400
        digest = flashcard_utils.content_hash(front_html, back_html)
        existing = db.execute("SELECT id FROM flashcards WHERE deck_id=? AND content_hash=?",
                              (deck_id, digest)).fetchone()
        if existing:
            return jsonify(ok=True, duplicate=True, card_id=existing["id"], deck_id=deck_id,
                           deck_name=deck["name"], message="这张卡片已在当前卡组中")
        note = db.execute(
            "INSERT INTO flashcard_notes(deck_id,front_html,back_html,tags,source) VALUES(?,?,?,?,?)",
            (deck_id, front_html, back_html, tags, source))
        position = db.execute("SELECT COALESCE(MAX(position),0)+1 FROM flashcards WHERE deck_id=?",
                              (deck_id,)).fetchone()[0]
        card = db.execute(
            "INSERT INTO flashcards(note_id,deck_id,template,front_html,back_html,"
            "content_hash,uid,position) VALUES(?,?,'basic',?,?,?,?,?)",
            (note.lastrowid, deck_id, front_html, back_html, digest, secrets.token_hex(12), position))
        db.commit()
        return jsonify(ok=True, duplicate=False, card_id=card.lastrowid, deck_id=deck_id,
                       deck_name=deck["name"], message=f"已加入「{deck['name']}」")
