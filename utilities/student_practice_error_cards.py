"""Private, owner-scoped card suggestions sourced from confirmed practice errors."""

import hashlib
import json

from utilities import card_suggestions


CARD_CATEGORIES = {
    "unclassified", "core_concept", "formula_condition", "solution_step",
    "common_mistake", "vocabulary", "strategy",
}

CARD_CATEGORY_OPTIONS = (
    ("core_concept", "核心概念"),
    ("formula_condition", "公式 / 适用条件"),
    ("solution_step", "解题步骤"),
    ("common_mistake", "易错辨析"),
    ("vocabulary", "词汇 / 固定搭配"),
    ("strategy", "题型策略"),
    ("unclassified", "待分类"),
)

ERROR_TO_CARD_CATEGORY = {
    "concept_gap": "core_concept",
    "misread": "common_mistake",
    "method": "solution_step",
    "calculation": "formula_condition",
    "language": "vocabulary",
    "careless": "common_mistake",
    "other": "common_mistake",
    "unclassified": "unclassified",
}


def _json_list(value):
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def get_confirmed_source(db, student_id, error_event_id):
    """Return a minimal AI context for a confirmed event belonging to this student."""
    row = db.execute(
        "SELECT e.id AS event_id,e.student_id,e.attempt_id,e.variant_id,e.subject AS event_subject,"
        "e.question_type AS event_question_type,e.concepts_json,e.category,e.candidate_text,"
        "e.student_text,e.status,v.subject,v.title,v.question_type,v.tested_concepts_json,"
        "v.source_type,v.source_record_id,v.stem,v.answer,v.solution,a.answer_text "
        "FROM student_practice_error_events e "
        "JOIN student_variant_questions v ON v.id=e.variant_id AND v.student_id=e.student_id "
        "JOIN student_variant_attempts a ON a.id=e.attempt_id AND a.student_id=e.student_id "
        "AND a.variant_id=e.variant_id "
        "WHERE e.id=? AND e.student_id=? AND e.status='confirmed' "
        "AND e.category<>'unclassified' AND a.status='completed' "
        "AND a.verdict IN ('incorrect','partially_correct') "
        "AND COALESCE(v.saved_at,'')<>''",
        (error_event_id, student_id),
    ).fetchone()
    if row is None:
        return None

    concepts = _json_list(row["tested_concepts_json"])
    question = {
        "subject": row["subject"] or row["event_subject"] or "",
        "stem": row["stem"] or "",
        "target_stem": row["stem"] or "",
        "answer": row["answer"] or "",
        "target_answer": row["answer"] or "",
        "solution": row["solution"] or "",
        "target_solution": row["solution"] or "",
        "tags": concepts,
        "target_tags": concepts,
        "target_parts": [],
        "selected_part_keys": [],
        "mother_context": {},
        "figure_complexity": "",
        "question_type": row["question_type"] or row["event_question_type"] or "",
        "title": row["title"] or "",
        "source_type": row["source_type"] or "",
        "source_record_id": row["source_record_id"],
    }
    # The attempt answer is passed only to the explicit AI request; it is not put in
    # the saved note lineage snapshot or returned by this module's public helpers.
    note = {
        "student_answer": row["answer_text"] or "",
        "error_reason": row["student_text"] or row["candidate_text"] or "",
        "part_key": f"variant:{row['variant_id']}",
    }
    event = {
        "id": row["event_id"],
        "attempt_id": row["attempt_id"],
        "variant_id": row["variant_id"],
        "subject": question["subject"],
        "question_type": question["question_type"],
        "concepts": concepts,
        "category": row["category"],
        "candidate_text": row["candidate_text"] or "",
        "student_text": row["student_text"] or "",
        "status": row["status"],
    }
    return {"event": event, "question": question, "note": note}


def input_fingerprint(source):
    """Hash the exact confirmed error and variant snapshot between suggestion steps."""
    question = source["question"]
    event = source["event"]
    payload = {
        "event_id": event["id"],
        "attempt_id": event["attempt_id"],
        "variant_id": event["variant_id"],
        "status": event["status"],
        "category": event["category"],
        "student_text": event["student_text"],
        "candidate_text": event["candidate_text"],
        "subject": question["subject"],
        "question_type": question["question_type"],
        "title": question["title"],
        "stem": question["stem"],
        "answer": question["answer"],
        "solution": question["solution"],
        "concepts": question["tags"],
        "student_answer_hash": hashlib.sha256(
            source["note"]["student_answer"].encode("utf-8")).hexdigest(),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def source_snapshot(source):
    """Build an answer-free private lineage snapshot retained with the adopted card."""
    event, question = source["event"], source["question"]
    return {
        "event_id": event["id"],
        "attempt_id": event["attempt_id"],
        "variant_id": event["variant_id"],
        "subject": question["subject"],
        "question_type": question["question_type"],
        "title": question["title"][:300],
        "stem": question["stem"][:4000],
        "concepts": question["tags"][:12],
        "confirmed_category": event["category"],
        "confirmed_error": (event["student_text"] or event["candidate_text"])[:500],
    }


def lineage_hash(snapshot):
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def card_category(event_category):
    return ERROR_TO_CARD_CATEGORY.get(event_category, "common_mistake")


def reserve_suggestion_quota(db, student_id, error_event_id):
    """Atomically enforce per-error and per-student AI suggestion quotas."""
    db.execute("BEGIN IMMEDIATE")
    per_error = db.execute(
        "SELECT COUNT(*) FROM student_practice_card_suggestion_requests "
        "WHERE student_id=? AND error_event_id=? "
        "AND created_at>=datetime('now','-1 hour')",
        (student_id, error_event_id),
    ).fetchone()[0]
    per_day = db.execute(
        "SELECT COUNT(*) FROM student_practice_card_suggestion_requests "
        "WHERE student_id=? AND created_at>=datetime('now','-1 day')", (student_id,)
    ).fetchone()[0]
    if per_error >= 3 or per_day >= 10:
        db.rollback()
        return False
    db.execute(
        "DELETE FROM student_practice_card_suggestion_requests "
        "WHERE created_at<datetime('now','-30 days')")
    db.execute(
        "INSERT INTO student_practice_card_suggestion_requests(student_id,error_event_id) "
        "VALUES(?,?)", (student_id, error_event_id))
    db.commit()
    return True


def semantic_candidates(db, student_id, source):
    question = source["question"]
    return card_suggestions.match_system_cards(
        db, student_id, question["subject"], question["tags"], question["stem"],
        question["answer"], include_catalog_fingerprint=True)
