"""Rule-based similar-question lookup for authorized student notebook cards."""

from utilities import student_bank
from utilities import system_bank as bank
from utilities.student_subjects import normalize_subject


_GENERIC_ENGLISH_TAGS = {
    "英语", "语法", "词汇", "语法和词汇", "语法与词汇", "语法综合", "单项选择", "选择题",
    "选择最佳答案", "grammar", "vocabulary", "grammar & vocabulary", "grammar and vocabulary",
}


def _tag_set(values):
    tags = bank.tag_names(values)
    return {tag for tag in tags if tag.strip().casefold() not in _GENERIC_ENGLISH_TAGS}


def _source_parts(card):
    """Only use authorized target leaves; mother_context is reference prose, not evidence."""
    parts = card.get("target_parts")
    if isinstance(parts, list):
        return [part for part in parts if isinstance(part, dict)]
    tags = card.get("target_tags")
    if tags is None:
        tags = card.get("tags") or []
    return [{"stem": card.get("target_stem") or card.get("stem") or "",
             "tags": tags, "method_tags": card.get("target_method_tags") or []}]


def _safe_match(question, part, *, reasons, granularity, make_url):
    part_key = str(part.get("key") or "")
    return {
        "question_no": str(question.get("question_no") or question.get("source_key") or ""),
        "part_no": (str(part.get("source_no") or part.get("no") or "")
                    if granularity == "part" else ""),
        "granularity": granularity,
        "stem": str(part.get("stem") or "查看小问题干"),
        "subject": str(question.get("subject") or ""),
        "material": str(question.get("paper_title") or ""),
        "year": question.get("year"),
        "exam_type": str(question.get("exam_type") or ""),
        "reasons": reasons,
        "url": make_url(question["id"], part_key if granularity == "part" else ""),
    }


def _bank_matches(db, card, make_url):
    """Reuse the established bank matcher, but resolve self identity in bank namespace."""
    question_id = card.get("qid")
    question = bank.get_question(db, question_id) if question_id else None
    if not question:
        return {"version": "rules-v1", "granularity": "question"}, []
    paper = bank.get_paper(db, question["paper_id"])
    keys = card.get("selected_part_keys") or []
    found, policy = student_bank.similar_questions(db, question, keys=keys, paper=paper)
    granularity = policy.get("granularity", "question")
    matches = []
    for item in found:
        data = item.get("data") or {}
        # English part matches carry a direct part key/no; question-level results
        # carry the complete question's root data.
        if granularity == "part":
            part = next((candidate for candidate in bank.walk_parts(data)
                         if candidate.get("key") == item.get("part_key")), None)
            if part is None:
                part = {"key": item.get("part_key"), "no": item.get("part_no"),
                        "stem": item.get("stem")}
        else:
            part = data or {"no": item.get("question_no"), "stem": item.get("stem")}
        matches.append(_safe_match(item, part, reasons=list(item.get("reasons") or []),
                                   granularity=granularity, make_url=make_url))
    public_policy = {"version": policy.get("version", "rules-v1"),
                     "granularity": granularity}
    return public_policy, matches


def _other_source_matches(db, card, make_url):
    source_parts = _source_parts(card)
    source_tags = set().union(*(_tag_set(part.get("tags")) for part in source_parts)) if source_parts else set()
    source_methods = set().union(*(_tag_set(part.get("method_tags")) for part in source_parts)) if source_parts else set()
    subject = normalize_subject(card.get("subject"))
    base_policy = student_bank.similarity_policy(db)
    policy = {"version": "rules-v1-target-parts", "granularity": "part"}
    if not subject or not (source_tags or source_methods):
        return policy, []

    rows = db.execute(
        "SELECT b.*,p.title AS paper_title,p.subject,p.year,p.exam_type "
        "FROM system_bank_questions b JOIN system_bank_papers p ON p.id=b.paper_id "
        "WHERE p.subject=?", (subject,)).fetchall()
    ranked = []
    for row in rows:
        question = bank._question_view(row)
        leaves = [part for part in bank.walk_parts(question["data"])
                  if not (part.get("subquestions") or [])]
        question_has_parts = any(part.get("subquestions") for part in bank.walk_parts(question["data"]))
        for part in leaves:
            tags, methods = _tag_set(part.get("tags")), _tag_set(part.get("method_tags"))
            shared_tags, shared_methods = source_tags & tags, source_methods & methods
            if not shared_tags and not shared_methods:
                continue
            reasons = []
            if shared_tags:
                reasons.append("共同知识点：" + "、".join(sorted(shared_tags)[:3]))
            if shared_methods:
                reasons.append("相同方法：" + "、".join(sorted(shared_methods)[:2]))
            granularity = "part" if question_has_parts else "question"
            result = _safe_match(question, part, reasons=reasons,
                                 granularity=granularity, make_url=make_url)
            rank = (len(shared_tags), len(shared_methods),
                    base_policy["tag_weight"] * len(shared_tags)
                    + base_policy["method_weight"] * len(shared_methods),
                    str(question.get("id")), str(part.get("key") or ""))
            ranked.append((rank, result))
    ranked.sort(key=lambda entry: (-entry[0][0], -entry[0][1], -entry[0][2],
                                   entry[0][3], entry[0][4]))
    return policy, [match for _, match in ranked[:base_policy["limit"]]]


def find_similar(db, source_type, authorized_card, *, make_url):
    """Return a public policy and redacted matches from a previously authorized card."""
    if source_type == "bank":
        return _bank_matches(db, authorized_card, make_url)
    return _other_source_matches(db, authorized_card, make_url)
