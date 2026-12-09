# -*- coding: utf-8 -*-
"""错题 → 系统卡片匹配 + AI 建卡建议。

匹配完全在本地完成，不消耗 AI：先按学科筛选学生可见的系统卡，
再用标签交集与题干二元组相似度排序。AI 只负责生成系统卡之外的候选。
"""
import re

from utilities import flashcards as flashcard_utils
from utilities import llm

MAX_MATCHES = 4
MAX_SUGGESTIONS = 3

CARD_PROMPT = """你是中学{subject}老师的复习卡片设计助手。请根据下面这道错题，生成 2-3 张适合间隔重复的原子卡片。

建卡原则：
1. 一张卡只考一个知识点；正面提出具体问题，背面给简短、可自检的答案。
2. 优先把错误原因转成“提醒卡”（例如：看到某条件时先检查什么），再提炼知识点卡。
3. 不要重复“系统已有卡片”里已经覆盖的内容。
4. 不依赖图片；如果必须依赖图形，请在正面写清已知条件。
5. 使用中文纯文本，不要 Markdown、不要 HTML。

只输出 JSON，格式：
{{"cards":[{{"front":"正面问题","back":"背面答案","tags":"标签1 标签2","kind":"knowledge 或 error","reason":"为什么建这张卡","confidence":0.8}}]}}

题目：
{stem}

知识点标签：{tags}
我的答案：{student_answer}
错误原因：{error_reason}
参考答案：{reference}

系统已有卡片：
{matches}
"""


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


def match_system_cards(db, student_id, subject, tags, stem, answer="", limit=MAX_MATCHES):
    """在学生可见的已发布系统卡中找最相近的几张。"""
    subject = (subject or "").strip()
    params = [student_id, student_id]
    subject_clause = ""
    if subject and subject not in ("作业", "考试", "其他"):
        subject_clause = "AND (d.subject=? OR d.subject='') "
        params.append(subject)
    rows = db.execute(
        "SELECT c.id, c.front_html, c.back_html, d.name AS deck_name, d.subject, n.tags "
        "FROM flashcards c "
        "JOIN flashcard_decks d ON d.id=c.deck_id "
        "JOIN flashcard_notes n ON n.id=c.note_id "
        "WHERE d.scope='system' AND d.status='published' "
        "AND ((d.course_id IS NOT NULL AND EXISTS("
        "  SELECT 1 FROM enrollments e WHERE e.course_id=d.course_id AND e.student_id=?)) "
        "OR (d.course_id IS NULL AND EXISTS("
        "  SELECT 1 FROM student_deck_subscriptions s WHERE s.deck_id=d.id AND s.student_id=?))) "
        + subject_clause +
        "LIMIT 600",
        tuple(params)).fetchall()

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
            "front": front[:600],
            "back": back[:1200],
            "tags": row["tags"] or "",
            "deck_name": row["deck_name"],
            "reason": reason,
            "score": round(score, 2),
        })
    scored.sort(key=lambda item: item["score"], reverse=True)
    return scored[:limit]


def generate_card_suggestions(question, note, matches, api_url, api_key, model, *, usage_hook=None):
    """调用 AI 生成候选卡；返回 (cards, error)。"""
    stem = (question.get("stem") or "").strip()
    if not stem:
        return [], "题干为空，无法生成建卡建议"
    tag_list = [str(tag).strip() for tag in (question.get("tags") or []) if str(tag).strip()][:12]
    reference = "；".join(
        value for value in ((question.get("answer") or "").strip(), (question.get("solution") or "").strip())
        if value)[:4000]
    match_text = "\n".join(
        f"- 正面：{item['front'][:300]}\n  背面：{item['back'][:500]}"
        for item in matches) or "无"
    prompt = CARD_PROMPT.format(
        subject=(str(question.get("subject") or "学科").strip()[:40] or "学科"),
        stem=stem[:8000],
        tags="、".join(tag_list) or "未匹配到明确考点",
        student_answer=(note.get("student_answer") or "未填写")[:2000],
        error_reason=(note.get("error_reason") or "未填写")[:1000],
        reference=reference or "未提供",
        matches=match_text,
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
