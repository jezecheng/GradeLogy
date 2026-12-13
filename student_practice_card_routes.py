"""Student-owned practice-error card suggestion, generation and adoption routes."""

import hashlib
import json
import logging
import secrets
import time

from flask import jsonify, request, session

from utilities import card_suggestions, flashcards as flashcard_utils
from utilities import student_practice_error_cards as practice_cards

log = logging.getLogger("gradelogy.student_practice_cards")

def _private_json(payload, status=200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "private, no-store"
    return response


def register(registry, role_required, *, get_db, get_student_id, ai_course,
             personal_decks, ensure_personal_deck, start_operation, finish_operation):
    def decks_for(db, student_id):
        return [{"id": row["id"], "name": row["name"]}
                for row in personal_decks(db, student_id)]

    @registry.route(
        "/student/practice-errors/<int:error_event_id>/card-suggestions", methods=["POST"])
    @role_required("student")
    def practice_error_card_suggestions(error_event_id):
        db = get_db()
        student_id = get_student_id()
        source = practice_cards.get_confirmed_source(db, student_id, error_event_id)
        if source is None:
            return _private_json({"ok": False, "error": "已确认错因不存在或无权访问"}, 404)
        question = source["question"]
        matches, catalog_hash = practice_cards.semantic_candidates(db, student_id, source)
        decks = decks_for(db, student_id)
        default_deck_id = decks[0]["id"] if decks else 0
        teacher_id, endpoint, config_error = ai_course(db, student_id, question)
        if config_error or not endpoint:
            return _private_json({
                "ok": True, "local_only": True, "matches": matches,
                "decks": decks, "default_deck_id": default_deck_id,
                "category": practice_cards.card_category(source["event"]["category"]),
                "notice": (config_error or "AI 配置暂不可用")
                          + "；当前仅完成本地召回，可手动编辑并创建个人卡片，未做 AI 语义判重。",
            })
        if not practice_cards.reserve_suggestion_quota(db, student_id, error_event_id):
            return _private_json({"ok": False, "error": "这条错因的建卡建议次数已达上限，请稍后再试"}, 429)

        api_url, api_key, model = endpoint
        operation = start_operation(
            teacher_id, "student_practice_card_dedup", model,
            resource_key=f"practice-error:{error_event_id}")
        try:
            classified, uncovered, error = card_suggestions.judge_system_card_matches(
                question, source["note"], matches, api_url, api_key, model,
                usage_hook=operation.get("usage_hook"))
        except Exception as exc:
            log.exception("练习错因系统卡语义查重异常 student=%s event=%s",
                          student_id, error_event_id)
            finish_operation(operation, "failed", str(exc))
            return _private_json({
                "ok": False, "error": "系统卡语义查重暂时失败，请稍后重试",
                "matches": matches, "decks": decks,
                "default_deck_id": default_deck_id,
            }, 502)
        if error:
            finish_operation(operation, "failed", error)
            return _private_json({"ok": False, "error": error, "matches": matches,
                                  "decks": decks, "default_deck_id": default_deck_id}, 502)

        fully_covered = bool(not uncovered and any(
            match.get("ai_confirmed") for match in classified))
        if fully_covered:
            finish_operation(operation, "success", result={
                "match_count": len(classified), "uncovered_count": 0,
                "fully_covered": True})
            return _private_json({
                "ok": True, "fully_covered": True, "matches": classified,
                "decks": decks, "default_deck_id": default_deck_id,
                "category": practice_cards.card_category(source["event"]["category"]),
                "notice": "已有系统卡明确完整覆盖相关知识点；为避免重复，不生成个人卡片建议。",
            })
        if not uncovered:
            uncovered = ["已确认错因对应的个人提醒"]

        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        session_id = str(session.get("sid") or "")
        if not session_id:
            finish_operation(operation, "failed", "会话标识缺失")
            return _private_json({"ok": False, "error": "登录会话已失效，请刷新页面后重试"}, 401)
        now_ts = int(time.time())
        decisions = {
            "matches": [{key: match.get(key) for key in (
                "card_id", "ai_coverage", "ai_confidence", "ai_confirmed", "ai_reason")}
                for match in classified],
            "uncovered_points": uncovered,
        }
        db.execute("DELETE FROM student_practice_card_suggestion_stages WHERE expires_at<=?",
                   (now_ts,))
        db.execute(
            "INSERT INTO student_practice_card_suggestion_stages"
            "(token_hash,student_id,session_id,error_event_id,input_hash,candidate_hash,"
            "decisions_json,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (token_hash, student_id, session_id, error_event_id,
             practice_cards.input_fingerprint(source), catalog_hash,
             json.dumps(decisions, ensure_ascii=False), now_ts, now_ts + 900))
        db.commit()
        finish_operation(operation, "success", result={
            "match_count": len(classified), "uncovered_count": len(uncovered)})
        return _private_json({
            "ok": True, "stage_token": token, "matches": classified,
            "uncovered_points": uncovered, "decks": decks,
            "default_deck_id": default_deck_id,
            "category": practice_cards.card_category(source["event"]["category"]),
        })

    @registry.route(
        "/student/practice-errors/<int:error_event_id>/card-suggestions/generate",
        methods=["POST"])
    @role_required("student")
    def practice_error_card_suggestion_generate(error_event_id):
        db = get_db()
        student_id = get_student_id()
        source = practice_cards.get_confirmed_source(db, student_id, error_event_id)
        if source is None:
            return _private_json({"ok": False, "error": "已确认错因不存在或无权访问"}, 404)
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {"stage_token"}:
            return _private_json({"ok": False, "error": "查重请求格式无效"}, 400)
        token = data.get("stage_token")
        if not isinstance(token, str) or not token or len(token) > 128:
            return _private_json({"ok": False, "error": "查重结果无效，请重新查重"}, 400)
        teacher_id, endpoint, config_error = ai_course(db, student_id, source["question"])
        if config_error or not endpoint:
            return _private_json({"ok": False, "error": config_error or "AI 配置暂不可用"}, 503)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        db.execute("BEGIN IMMEDIATE")
        stage = db.execute(
            "SELECT * FROM student_practice_card_suggestion_stages WHERE token_hash=?",
            (token_hash,)).fetchone()
        now_ts = int(time.time())
        if (not stage or stage["student_id"] != student_id
                or stage["session_id"] != str(session.get("sid") or "")
                or stage["error_event_id"] != error_event_id
                or stage["expires_at"] <= now_ts):
            db.rollback()
            return _private_json({"ok": False, "error": "查重结果已失效或不属于当前会话，请重新查重"}, 409)
        if stage["input_hash"] != practice_cards.input_fingerprint(source):
            db.execute("DELETE FROM student_practice_card_suggestion_stages WHERE token_hash=?",
                       (token_hash,))
            db.commit()
            return _private_json({"ok": False, "error": "错因或练习题已变化，请重新查重"}, 409)
        current_candidates, catalog_hash = practice_cards.semantic_candidates(
            db, student_id, source)
        if stage["candidate_hash"] != catalog_hash:
            db.execute("DELETE FROM student_practice_card_suggestion_stages WHERE token_hash=?",
                       (token_hash,))
            db.commit()
            return _private_json({"ok": False, "error": "可用系统卡已更新，请重新查重"}, 409)
        try:
            decisions = json.loads(stage["decisions_json"] or "{}")
        except (TypeError, ValueError):
            decisions = None
        if (not isinstance(decisions, dict)
                or not isinstance(decisions.get("matches"), list)
                or not isinstance(decisions.get("uncovered_points"), list)):
            db.execute("DELETE FROM student_practice_card_suggestion_stages WHERE token_hash=?",
                       (token_hash,))
            db.commit()
            return _private_json({"ok": False, "error": "查重结果格式无效，请重新查重"}, 409)
        by_id = {candidate["card_id"]: candidate for candidate in current_candidates}
        classified = []
        for decision in decisions["matches"]:
            card_id = decision.get("card_id") if isinstance(decision, dict) else None
            if (not isinstance(card_id, int) or isinstance(card_id, bool)
                    or card_id not in by_id):
                db.rollback()
                return _private_json({"ok": False, "error": "查重候选已失效，请重新查重"}, 409)
            match = dict(by_id[card_id])
            match.update({key: decision.get(key) for key in (
                "ai_coverage", "ai_confidence", "ai_confirmed", "ai_reason")})
            classified.append(match)
        uncovered = decisions["uncovered_points"]
        db.execute("DELETE FROM student_practice_card_suggestion_stages WHERE token_hash=?",
                   (token_hash,))
        db.commit()

        api_url, api_key, model = endpoint
        operation = start_operation(
            teacher_id, "student_practice_card_suggestions", model,
            resource_key=f"practice-error:{error_event_id}")
        try:
            cards, error = card_suggestions.generate_card_suggestions(
                source["question"], source["note"], classified, api_url, api_key, model,
                usage_hook=operation.get("usage_hook"), uncovered_points=uncovered)
        except Exception as exc:
            log.exception("练习错因知识卡建议生成异常 student=%s event=%s",
                          student_id, error_event_id)
            finish_operation(operation, "failed", str(exc))
            return _private_json({"ok": False, "error": "知识卡建议生成暂时失败，请重新查重后重试"}, 502)
        if error:
            finish_operation(operation, "failed", error)
            return _private_json({"ok": False, "error": error}, 502)
        category = practice_cards.card_category(source["event"]["category"])
        for card in cards:
            card["category"] = category
        finish_operation(operation, "success", result={
            "card_count": len(cards), "match_count": len(classified),
            "uncovered_count": len(uncovered)})
        decks = decks_for(db, student_id)
        return _private_json({"ok": True, "cards": cards, "matches": classified,
                              "decks": decks,
                              "default_deck_id": decks[0]["id"] if decks else 0,
                              "category": category})

    @registry.route(
        "/student/practice-errors/<int:error_event_id>/cards/adopt", methods=["POST"])
    @role_required("student")
    def practice_error_card_adopt(error_event_id):
        db = get_db()
        student_id = get_student_id()
        data = request.get_json(silent=True)
        allowed = {"front", "back", "tags", "category", "deck_id"}
        if not isinstance(data, dict) or set(data) - allowed:
            return _private_json({"ok": False, "error": "采纳卡片的请求字段无效"}, 400)
        front = data.get("front")
        back = data.get("back")
        category = data.get("category")
        tags = data.get("tags", "")
        deck_id = data.get("deck_id", 0)
        if (not isinstance(front, str) or not isinstance(back, str)
                or len(front) > flashcard_utils.MAX_FRONT_CHARS
                or len(back) > flashcard_utils.MAX_BACK_CHARS):
            return _private_json({"ok": False, "error": "卡片正反面无效或过长"}, 400)
        if not isinstance(category, str) or category not in practice_cards.CARD_CATEGORIES - {"unclassified"}:
            return _private_json({"ok": False, "error": "卡片类别无效"}, 400)
        if not isinstance(tags, (str, list, tuple)):
            return _private_json({"ok": False, "error": "卡片标签无效"}, 400)
        if isinstance(deck_id, bool) or not isinstance(deck_id, int) or deck_id < 0:
            return _private_json({"ok": False, "error": "卡组参数无效"}, 400)
        front_html = flashcard_utils.sanitize_html(front)
        back_html = flashcard_utils.sanitize_html(back)
        if (not flashcard_utils.plain_text(front_html, 0)
                or not flashcard_utils.plain_text(back_html, 0)):
            return _private_json({"ok": False, "error": "卡片正面和背面都不能为空"}, 400)
        clean_tags = card_suggestions.normalize_tags(tags)

        source = practice_cards.get_confirmed_source(db, student_id, error_event_id)
        if source is None:
            return _private_json({"ok": False, "error": "已确认错因不存在或无权访问"}, 404)
        if deck_id:
            deck = db.execute(
                "SELECT * FROM flashcard_decks WHERE id=? AND scope='personal' AND owner_id=?",
                (deck_id, student_id)).fetchone()
            if not deck:
                return _private_json({"ok": False, "error": "卡组不存在或无权访问"}, 403)
        else:
            deck = ensure_personal_deck(
                db, student_id, "错因知识卡", subject=source["event"]["subject"])
            deck_id = deck["id"]

        digest = flashcard_utils.content_hash(front_html, back_html)
        duplicate = db.execute(
            "SELECT id FROM flashcards WHERE deck_id=? AND content_hash=?",
            (deck_id, digest)).fetchone()
        if duplicate:
            return _private_json({"ok": True, "duplicate": True,
                                  "card_id": duplicate["id"], "deck_id": deck_id,
                                  "deck_name": deck["name"],
                                  "message": "这个卡组里已经有相同的卡片"})

        snapshot = practice_cards.source_snapshot(source)
        source_hash = practice_cards.lineage_hash(snapshot)
        db.execute("BEGIN IMMEDIATE")
        deck = db.execute(
            "SELECT * FROM flashcard_decks WHERE id=? AND scope='personal' AND owner_id=?",
            (deck_id, student_id)).fetchone()
        if not deck:
            db.rollback()
            return _private_json({"ok": False, "error": "卡组不存在或无权访问"}, 403)
        # Recheck under the write lock so a concurrent dismissal/deletion cannot
        # leave a card adopted from an event that is no longer confirmed.
        current = practice_cards.get_confirmed_source(db, student_id, error_event_id)
        if current is None or practice_cards.input_fingerprint(current) != practice_cards.input_fingerprint(source):
            db.rollback()
            return _private_json({"ok": False, "error": "错因状态已变化，请刷新后再采纳"}, 409)
        duplicate = db.execute(
            "SELECT id FROM flashcards WHERE deck_id=? AND content_hash=?",
            (deck_id, digest)).fetchone()
        if duplicate:
            db.rollback()
            return _private_json({"ok": True, "duplicate": True,
                                  "card_id": duplicate["id"], "deck_id": deck_id,
                                  "deck_name": deck["name"],
                                  "message": "这个卡组里已经有相同的卡片"})
        note = db.execute(
            "INSERT INTO flashcard_notes"
            "(deck_id,front_html,back_html,tags,source,category,source_type,source_id,"
            "part_key,source_hash,source_snapshot_json) "
            "VALUES(?,?,?,?, 'manual',?,'practice_error',?,?,?,?)",
            (deck_id, front_html, back_html, clean_tags, category, error_event_id,
             f"variant:{source['event']['variant_id']}", source_hash,
             json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))))
        position = db.execute(
            "SELECT COALESCE(MAX(position),0)+1 FROM flashcards WHERE deck_id=?",
            (deck_id,)).fetchone()[0]
        card = db.execute(
            "INSERT INTO flashcards(note_id,deck_id,template,front_html,back_html,"
            "content_hash,uid,position) VALUES(?,?,'basic',?,?,?,?,?)",
            (note.lastrowid, deck_id, front_html, back_html, digest,
             secrets.token_hex(12), position))
        db.commit()
        return _private_json({"ok": True, "duplicate": False,
                              "card_id": card.lastrowid, "deck_id": deck_id,
                              "deck_name": deck["name"],
                              "message": f"已加入「{deck['name']}」"})
