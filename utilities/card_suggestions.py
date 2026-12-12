# -*- coding: utf-8 -*-
"""错题 → 系统卡本地召回、AI 语义判重与缺口建卡建议。"""
from .prompt_registry import get_prompt_text
import hashlib
import json
import math
import re

from utilities import flashcards as flashcard_utils
from utilities import llm

MAX_MATCHES = 8
MAX_SUGGESTIONS = 3
MAX_PROMPT_PARTS = 12
AI_MATCH_CONFIDENCE = 0.8

MATCH_PROMPT = get_prompt_text("legacy.card_suggestions.match_prompt")

CARD_PROMPT = get_prompt_text("legacy.card_suggestions.card_prompt")

def _normalize(text):
    return re.sub(r"[\W_]+", "", (text or "").lower())


def _bigrams(text):
    text = _normalize(text)
    if len(text) < 2:
        return {text} if text else set()
    return {text[index:index + 2] for index in range(len(text) - 1)}


def _dice(left, right):
    left_set, right_set = _bigrams(left), _bigrams(right)
    if not left_set or not right_set:
        return 0.0
    return 2 * len(left_set & right_set) / (len(left_set) + len(right_set))


def _tag_set(tags):
    if isinstance(tags, (list, tuple, set)):
        parts = tags
    else:
        parts = re.split(r"[\s,，、;；]+", str(tags or ""))
    return {str(tag).strip().lower() for tag in parts if str(tag).strip()}


def _target_value(question, target_key, fallback_key):
    """Prefer explicit selected-part fields; an intentionally empty target stays empty."""
    if target_key in question:
        return question.get(target_key)
    return question.get(fallback_key)


def _prompt_parts(question):
    parts = question.get("target_parts")
    if not isinstance(parts, list) or not parts:
        parts = [{
            "part_key": "",
            "stem": _target_value(question, "target_stem", "stem") or "",
            "tags": _target_value(question, "target_tags", "tags") or [],
        }]
    return [{
        "part_key": str(part.get("part_key") or "")[:200],
        "stem": str(part.get("stem") or "")[:6000],
        "tags": [str(tag).strip()[:120] for tag in (part.get("tags") or [])
                 if str(tag).strip()][:6],
        "answer": str(part.get("answer") or "")[:2000],
        "solution": str(part.get("solution") or "")[:4000],
    } for part in parts[:MAX_PROMPT_PARTS] if isinstance(part, dict)]


def _mother_context(question):
    context = question.get("mother_context")
    if isinstance(context, dict):
        parts = context.get("parts") or []
        safe_parts = [{
            "part_key": str(part.get("part_key") or "")[:200],
            "stem": str(part.get("stem") or "")[:6000],
            "answer": str(part.get("answer") or "")[:2000],
            "solution": str(part.get("solution") or "")[:4000],
            "role": "reference_only",
        } for part in parts[:12] if isinstance(part, dict)]
        return {"role": "reference_only", "parts": safe_parts,
                "stem": str(context.get("stem") or "")[:6000], "tags": [], "method_tags": []}
    return {"role": "reference_only", "parts": [], "stem": str(context or ""),
            "tags": [], "method_tags": []}


def normalize_tags(tags, limit=flashcard_utils.MAX_TAGS_CHARS):
    parts = re.split(r"[\s,，、;；]+", " ".join(tags) if isinstance(tags, (list, tuple, set)) else str(tags or ""))
    cleaned, seen = [], set()
    for part in parts:
        tag = part.strip()[:30]
        key = tag.lower()
        if tag and key not in seen:
            seen.add(key)
            cleaned.append(tag)
        if len(cleaned) >= 12:
            break
    return " ".join(cleaned)[:limit]


def question_fingerprint(question, note):
    """Stable check that the wrong question/answer did not change between AI steps."""
    payload = {
        "subject": question.get("subject") or "",
        "stem": _target_value(question, "target_stem", "stem") or "",
        "tags": _target_value(question, "target_tags", "tags") or [],
        "target_parts": _prompt_parts(question),
        "selected_part_keys": question.get("selected_part_keys") or [],
        "mother_context": _mother_context(question),
        "answer": _target_value(question, "target_answer", "answer") or "",
        "solution": _target_value(question, "target_solution", "solution") or "",
        "student_answer": note.get("student_answer") or "",
        "error_reason": note.get("error_reason") or "",
        "figure_complexity": question.get("figure_complexity") or "",
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def match_system_cards(db, student_id, subject, tags, stem, answer="", limit=MAX_MATCHES,
                       *, include_catalog_fingerprint=False):
    """召回已发布的全局系统卡和学生已选课程中的候选。"""
    subject = (subject or "").strip()
    params = [student_id]
    subject_clause = ""
    if subject and subject not in ("作业", "考试", "其他"):
        subject_clause = "AND (d.subject=? OR d.subject='') "
        params.append(subject)
    rows = db.execute(
        "SELECT c.id, c.uid, c.content_hash, c.front_html, c.back_html, "
        "d.id AS deck_id, d.course_id, d.version, d.name AS deck_name, d.subject, n.tags, "
        "CASE WHEN d.course_id IS NOT NULL THEN 1 ELSE EXISTS("
        "SELECT 1 FROM student_deck_subscriptions s "
        "WHERE s.deck_id=d.id AND s.student_id=?) END AS joined "
        "FROM flashcards c "
        "JOIN flashcard_decks d ON d.id=c.deck_id "
        "JOIN flashcard_notes n ON n.id=c.note_id "
        "WHERE d.scope='system' AND d.status='published' "
        "AND (d.course_id IS NULL OR EXISTS("
        "  SELECT 1 FROM enrollments e WHERE e.course_id=d.course_id AND e.student_id=?)) "
        + subject_clause + "ORDER BY c.id",
        tuple([student_id, *params])).fetchall()

    catalog_digest = hashlib.sha256()
    for row in rows:
        snapshot_row = [row[key] for key in (
            "id", "uid", "content_hash", "front_html", "back_html", "deck_id",
            "course_id", "version", "deck_name", "subject", "tags")]
        catalog_digest.update(json.dumps(
            snapshot_row, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        catalog_digest.update(b"\n")

    wanted_tags = _tag_set(tags)
    scored = []
    for row in rows:
        front = flashcard_utils.plain_text(row["front_html"], 0)
        back = flashcard_utils.plain_text(row["back_html"], 0)
        if not front:
            continue
        overlap = wanted_tags & _tag_set(row["tags"])
        text_score = max(
            _dice(stem, front),
            _dice(stem, front + " " + back),
            _dice(answer, back) if answer else 0.0,
        )
        if not overlap and text_score < 0.28:
            continue
        score = len(overlap) * 3 + text_score
        reason = ("标签匹配：" + "、".join(sorted(overlap))) if overlap else "题干表述相近"
        scored.append({
            "card_id": row["id"],
            "deck_id": row["deck_id"],
            "course_id": row["course_id"],
            "joined": bool(row["joined"]),
            "front": front[:600],
            "back": back[:1200],
            "tags": row["tags"] or "",
            "deck_name": row["deck_name"],
            "reason": reason,
            "score": round(score, 2),
        })
    scored.sort(key=lambda item: (-item["score"], item["card_id"]))
    result = scored[:limit]
    if include_catalog_fingerprint:
        return result, catalog_digest.hexdigest()
    return result


def judge_system_card_matches(question, note, candidates, api_url, api_key, model, *, usage_hook=None):
    """AI-semantic classification of locally retrieved system-card candidates."""
    if len(question.get("target_parts") or []) > MAX_PROMPT_PARTS:
        return [], [], "本次选中小问较多，请缩小范围后再做卡片查重"
    by_id = {item["card_id"]: item for item in candidates}
    reference = "；".join(
        value for value in ((_target_value(question, "target_answer", "answer") or "").strip(),
                            (_target_value(question, "target_solution", "solution") or "").strip()) if value
    )[:4000]
    target_stem = str(_target_value(question, "target_stem", "stem") or "").strip()
    target_tags = _target_value(question, "target_tags", "tags") or []
    candidate_text = "\n".join(
        f"- card_id={card_id}; 卡组={item['deck_name']}; 正面={item['front'][:500]}; "
        f"背面={item['back'][:800]}; 标签={item['tags']}"
        for card_id, item in by_id.items()
    ) or "当前本地召回范围内没有候选卡；请明确列出需要生成的核心知识点/错因。"
    prompt = MATCH_PROMPT.format(
        subject=(str(question.get("subject") or "学科").strip()[:40] or "学科"),
        stem=target_stem[:8000],
        tags="、".join(str(tag).strip() for tag in target_tags
                       if str(tag).strip())[:1000] or "未匹配到明确考点",
        selected_parts=json.dumps(_prompt_parts(question), ensure_ascii=False),
        mother_context=json.dumps(_mother_context(question), ensure_ascii=False),
        student_answer_part_key=str(note.get("part_key") or "未指定")[:200],
        student_answer=(note.get("student_answer") or "未填写")[:2000],
        error_reason=(note.get("error_reason") or "未填写")[:1000],
        reference=reference or "未提供",
        matches=candidate_text,
    )
    reply, finish, error = llm.chat(
        api_url, api_key, model, [{"type": "text", "text": prompt}],
        max_tokens=2048, timeout=90, retries=1, usage_hook=usage_hook,
        stage="student_card_semantic_dedup",
    )
    if error:
        return [], [], f"系统卡语义查重失败：{error}"
    if finish == "length":
        return [], [], "系统卡语义查重输出被截断，请重新查重"
    data = llm.extract_json(reply)
    raw_matches = data.get("matches") if isinstance(data, dict) else None
    raw_uncovered = data.get("uncovered_points") if isinstance(data, dict) else None
    if not isinstance(raw_matches, list) or not isinstance(raw_uncovered, list):
        return [], [], "AI 未返回完整的系统卡查重结果"

    classified, seen = [], set()
    for item in raw_matches:
        if not isinstance(item, dict):
            return [], [], "AI 返回的系统卡匹配项格式无效"
        card_id = item.get("card_id")
        coverage = str(item.get("coverage") or "").strip().lower()
        if (not isinstance(card_id, int) or isinstance(card_id, bool)
                or card_id not in by_id or card_id in seen
                or coverage not in ("full", "partial", "related")):
            return [], [], "AI 返回了无效或重复的系统卡匹配项"
        try:
            raw_confidence = item.get("confidence")
            if isinstance(raw_confidence, bool):
                raise ValueError("boolean confidence")
            raw_confidence = float(raw_confidence)
            if not math.isfinite(raw_confidence):
                raise ValueError("non-finite confidence")
            confidence = round(min(1.0, max(0.0, raw_confidence)), 2)
        except (TypeError, ValueError):
            return [], [], "AI 返回的系统卡匹配置信度无效"
        candidate = dict(by_id[card_id])
        candidate.update(
            ai_coverage=coverage,
            ai_confidence=confidence,
            ai_reason=str(item.get("reason") or "").strip()[:300],
            ai_confirmed=(coverage == "full" and confidence >= AI_MATCH_CONFIDENCE),
        )
        classified.append(candidate)
        seen.add(card_id)

    if len(raw_uncovered) > 12:
        return [], [], "AI 返回的未覆盖知识点过多，请重新查重"
    uncovered = []
    for value in raw_uncovered:
        if not isinstance(value, str) or not value.strip():
            return [], [], "AI 返回的未覆盖知识点格式无效"
        uncovered.append(value.strip()[:160])
    if not classified and not uncovered:
        return [], [], "AI 未能确认系统卡覆盖范围，请重新查重"
    if not uncovered and not any(item["ai_confirmed"] for item in classified):
        return [], [], "AI 未明确确认完整覆盖或列出缺口，请重新查重"
    return classified, uncovered, ""


def generate_card_suggestions(question, note, matches, api_url, api_key, model, *,
                              usage_hook=None, uncovered_points=None):
    """调用 AI 生成候选卡；返回 (cards, error)。"""
    if len(question.get("target_parts") or []) > MAX_PROMPT_PARTS:
        return [], "本次选中小问较多，请缩小范围后再生成卡片"
    stem = str(_target_value(question, "target_stem", "stem") or "").strip()
    if not stem:
        return [], "题干为空，无法生成建卡建议"
    selected_tags = _target_value(question, "target_tags", "tags") or []
    tag_list = [str(tag).strip() for tag in selected_tags if str(tag).strip()][:12]
    reference = "；".join(
        value for value in ((_target_value(question, "target_answer", "answer") or "").strip(),
                            (_target_value(question, "target_solution", "solution") or "").strip())
        if value)[:4000]
    match_text = "\n".join(
        f"- 查重判定={item.get('ai_coverage','candidate')}；正面：{item['front'][:300]}"
        f"\n  背面：{item['back'][:500]}"
        for item in matches) or "无"
    uncovered_text = "\n".join(f"- {point}" for point in (uncovered_points or [])) or "未提供明确缺口；仅生成系统卡未覆盖的提醒卡或知识点。"
    prompt = CARD_PROMPT.format(
        subject=(str(question.get("subject") or "学科").strip()[:40] or "学科"),
        stem=stem[:8000],
        tags="、".join(tag_list) or "未匹配到明确考点",
        selected_parts=json.dumps(_prompt_parts(question), ensure_ascii=False),
        mother_context=json.dumps(_mother_context(question), ensure_ascii=False),
        student_answer_part_key=str(note.get("part_key") or "未指定")[:200],
        student_answer=(note.get("student_answer") or "未填写")[:2000],
        error_reason=(note.get("error_reason") or "未填写")[:1000],
        reference=reference or "未提供",
        matches=match_text,
        uncovered_points=uncovered_text,
    )
    reply, finish, error = llm.chat(
        api_url, api_key, model, [{"type": "text", "text": prompt}],
        max_tokens=4096, timeout=120, retries=1, usage_hook=usage_hook,
        stage="student_card_suggestions")
    if error:
        return [], f"建卡建议生成失败：{error}"
    if finish == "length":
        return [], "建卡建议输出被截断，请稍后重试"
    data = llm.extract_json(reply)
    raw = data.get("cards") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return [], "AI 未返回可用的建卡建议"

    seen = {_normalize(item["front"]) for item in matches}
    cards = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        front = str(item.get("front") or "").strip()[:1000]
        back = str(item.get("back") or "").strip()[:4000]
        key = _normalize(front)
        if not front or not back or key in seen:
            continue
        seen.add(key)
        kind = str(item.get("kind") or "knowledge").strip().lower()
        if kind not in ("knowledge", "error"):
            kind = "knowledge"
        try:
            confidence = round(min(1.0, max(0.0, float(item.get("confidence") or 0.6))), 2)
        except (TypeError, ValueError):
            confidence = 0.6
        cards.append({
            "front": front,
            "back": back,
            "tags": normalize_tags(item.get("tags") or ""),
            "kind": kind,
            "reason": str(item.get("reason") or "").strip()[:200],
            "confidence": confidence,
        })
        if len(cards) >= MAX_SUGGESTIONS:
            break
    if not cards:
        return [], "AI 未返回可用的建卡建议，请稍后重试"
    return cards, ""
