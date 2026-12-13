"""Persistence and rate-limit rules for variants generated from notebook cards."""
import json

from utilities.student_variant_types import QUESTION_TYPE_LABELS
from utilities.student_practice_error_analytics import DEFAULT_WINDOW_DAYS
from utilities.student_practice_errors import ERROR_CATEGORIES


def _clean_tags(values):
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(str(tag).strip() for tag in values if str(tag).strip()))


def reserve_request(db, student_id, source_type, record_id):
    """Atomically enforce per-question and per-day quotas before a model call."""
    db.execute("BEGIN IMMEDIATE")
    per_question = db.execute(
        "SELECT COUNT(*) FROM student_variant_requests WHERE student_id=? AND source_type=? "
        "AND record_id=? AND created_at>=datetime('now','-1 hour')",
        (student_id, source_type, record_id)).fetchone()[0]
    per_day = db.execute("SELECT COUNT(*) FROM student_variant_requests WHERE student_id=? "
                         "AND created_at>=datetime('now','-1 day')", (student_id,)).fetchone()[0]
    if per_question >= 3 or per_day >= 10:
        db.rollback()
        return False
    db.execute("DELETE FROM student_variant_requests WHERE created_at<datetime('now','-30 days')")
    db.execute("INSERT INTO student_variant_requests(student_id,source_type,record_id) VALUES(?,?,?)",
               (student_id, source_type, record_id))
    db.commit()
    return True


def save_generated_variants(db, student_id, source_type, record_id, subject, model, variants,
                            *, target_tags=None, selected_parts=None):
    if isinstance(selected_parts, list):
        target_tags = [tag for part in selected_parts if isinstance(part, dict)
                       for tag in (part.get("tags") or [])
                       if isinstance(part.get("tags"), list)]
    target_tags = _clean_tags(target_tags)
    source_parts = [{
        "part_key": str(part.get("part_key") or ""),
        "source_no": str(part.get("source_no") or ""),
        "tags": _clean_tags(part.get("tags")),
    } for part in (selected_parts or []) if isinstance(part, dict)]
    stored = []
    for variant in variants:
        question_type = str(variant.get("question_type") or "").strip()
        tested_concepts = list(dict.fromkeys(str(tag).strip() for tag in
                                              (variant.get("tested_concepts") or [])
                                              if str(tag).strip()))
        cursor = db.execute(
            "INSERT INTO student_variant_questions(student_id,source_type,source_record_id,subject,title,"
            "question_type,tested_concepts_json,source_parts_json,stem,answer,solution,model) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (student_id, source_type, record_id, subject, variant["title"], question_type,
             json.dumps(tested_concepts, ensure_ascii=False),
             json.dumps(source_parts, ensure_ascii=False), variant["stem"],
             variant["answer"], variant["solution"], model))
        generated_at = db.execute(
            "SELECT generated_at FROM student_variant_questions WHERE id=?",
            (cursor.lastrowid,)).fetchone()["generated_at"]
        stored.append({**variant, "id": cursor.lastrowid, "model": model,
                       "question_type_label": QUESTION_TYPE_LABELS.get(question_type, "题型待标注"),
                       "target_tags": target_tags, "generated_at": generated_at})
    db.commit()
    return stored


def list_saved_variants(db, student_id):
    result = []
    for row in db.execute(
            "SELECT id,source_type,source_record_id,subject,title,question_type,tested_concepts_json,source_parts_json,"
            "stem,answer,solution,model,generated_at,saved_at "
            "FROM student_variant_questions WHERE student_id=? AND saved_at<>'' "
            "ORDER BY saved_at DESC,id DESC", (student_id,)):
        item = dict(row)
        try:
            item["tested_concepts"] = json.loads(item.pop("tested_concepts_json") or "[]")
        except (TypeError, ValueError):
            item["tested_concepts"] = []
        try:
            item["source_parts"] = json.loads(item.pop("source_parts_json") or "[]")
        except (TypeError, ValueError):
            item["source_parts"] = []
        item["question_type_label"] = QUESTION_TYPE_LABELS.get(
            item["question_type"], "题型待标注")
        result.append(item)
    return result


def list_saved_variant_page(db, student_id, *, subject=None, question_type=None,
                           source_type=None, source_record_id=None, practice_status=None,
                           practice_error_category=None, practice_error_concept=None,
                           variant_id=None, page=1, page_size=20):
    """Return one stable page of variants saved by this student only."""
    if (not isinstance(page, int) or isinstance(page, bool) or page < 1
            or not isinstance(page_size, int) or isinstance(page_size, bool)
            or page_size < 1):
        raise ValueError("page and page_size must be positive integers")
    if question_type not in (None, "", "grammar", "word_bank", "cloze", "reading",
                             "zh_to_en", "unknown"):
        raise ValueError("unsupported question_type")
    if source_type not in (None, "", "homework", "bank", "school", "manual"):
        raise ValueError("unsupported source_type")
    if source_record_id is not None and (
            not isinstance(source_record_id, int) or isinstance(source_record_id, bool)
            or source_record_id < 1):
        raise ValueError("source_record_id must be a positive integer")
    if variant_id is not None and (
            not isinstance(variant_id, int) or isinstance(variant_id, bool)
            or variant_id < 1):
        raise ValueError("variant_id must be a positive integer")
    if practice_status not in (None, "", "not_started", "pending", "completed",
                               "uncertain", "failed"):
        raise ValueError("unsupported practice_status")
    if practice_error_category not in (None, "") and (
            not isinstance(practice_error_category, str)
            or practice_error_category not in (ERROR_CATEGORIES - {"unclassified"})):
        raise ValueError("unsupported practice_error_category")
    if practice_error_concept not in (None, "") and (
            not isinstance(practice_error_concept, str)
            or len(practice_error_concept) > 120):
        raise ValueError("unsupported practice_error_concept")

    conditions = ["student_id=?", "saved_at<>''"]
    parameters = [student_id]
    if subject not in (None, ""):
        conditions.append("subject=?")
        parameters.append(subject)
    if question_type == "unknown":
        conditions.append("COALESCE(question_type,'')=''")
    elif question_type:
        conditions.append("question_type=?")
        parameters.append(question_type)
    if source_type:
        conditions.append("source_type=?")
        parameters.append(source_type)
    if source_record_id is not None:
        conditions.append("source_record_id=?")
        parameters.append(source_record_id)
    if variant_id is not None:
        conditions.append("id=?")
        parameters.append(variant_id)
    latest_status = (
        "SELECT latest.status FROM student_variant_attempts latest "
        "WHERE latest.student_id=? AND latest.variant_id=student_variant_questions.id "
        "ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1")
    latest_verdict = (
        "SELECT latest.verdict FROM student_variant_attempts latest "
        "WHERE latest.student_id=? AND latest.variant_id=student_variant_questions.id "
        "ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1")
    if practice_status == "not_started":
        conditions.append(
            "NOT EXISTS(SELECT 1 FROM student_variant_attempts attempt "
            "WHERE attempt.student_id=? AND attempt.variant_id=student_variant_questions.id)")
        parameters.append(student_id)
    elif practice_status:
        if practice_status == "pending":
            conditions.append(f"({latest_status}) IN ('queued','running')")
            parameters.append(student_id)
        elif practice_status == "completed":
            conditions.append(
                f"({latest_status})='completed' "
                f"AND COALESCE(({latest_verdict}),'')<>'uncertain'")
            parameters.extend((student_id, student_id))
        elif practice_status == "uncertain":
            conditions.append(f"({latest_status})='completed' AND ({latest_verdict})='uncertain'")
            parameters.extend((student_id, student_id))
        else:
            conditions.append(f"({latest_status})='failed'")
            parameters.append(student_id)
    if practice_error_category or practice_error_concept:
        event_conditions = [
            "event.student_id=student_variant_questions.student_id",
            "event.variant_id=student_variant_questions.id",
            "event.status='confirmed'",
            "event.created_at>=datetime('now',?)",
        ]
        event_parameters = [f"-{DEFAULT_WINDOW_DAYS} days"]
        if practice_error_category:
            event_conditions.append("event.category=?")
            event_parameters.append(practice_error_category)
        if practice_error_concept:
            event_conditions.append("instr(event.concepts_json,?)>0")
            event_parameters.append(json.dumps(practice_error_concept, ensure_ascii=False))
        conditions.append(
            "EXISTS(SELECT 1 FROM student_practice_error_events AS event WHERE "
            + " AND ".join(event_conditions) + ")")
        parameters.extend(event_parameters)
    where_sql = " AND ".join(conditions)

    subjects = [row[0] for row in db.execute(
        "SELECT DISTINCT subject FROM student_variant_questions "
        "WHERE student_id=? AND saved_at<>'' AND subject<>'' ORDER BY subject",
        (student_id,))]
    stored_question_types = [row[0] for row in db.execute(
        "SELECT DISTINCT COALESCE(NULLIF(question_type,''),'unknown') "
        "FROM student_variant_questions WHERE student_id=? AND saved_at<>'' "
        "ORDER BY COALESCE(NULLIF(question_type,''),'unknown')", (student_id,))]
    total = db.execute(
        f"SELECT COUNT(*) FROM student_variant_questions WHERE {where_sql}",
        tuple(parameters)).fetchone()[0]
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    offset = (page - 1) * page_size
    rows = db.execute(
        "SELECT id,source_type,source_record_id,subject,title,question_type,tested_concepts_json,"
        "source_parts_json,stem,answer,solution,model,generated_at,saved_at "
        f"FROM student_variant_questions WHERE {where_sql} "
        "ORDER BY saved_at DESC,id DESC LIMIT ? OFFSET ?",
        (*parameters, page_size, offset))

    items = []
    for row in rows:
        item = dict(row)
        try:
            item["tested_concepts"] = json.loads(item.pop("tested_concepts_json") or "[]")
        except (TypeError, ValueError):
            item["tested_concepts"] = []
        try:
            item["source_parts"] = json.loads(item.pop("source_parts_json") or "[]")
        except (TypeError, ValueError):
            item["source_parts"] = []
        item["question_type_label"] = QUESTION_TYPE_LABELS.get(
            item["question_type"], "题型待标注")
        items.append(item)
    return {"items": items, "total": total, "page": page, "page_size": page_size,
            "pages": pages, "subjects": subjects,
            "stored_question_types": stored_question_types}


def save_variant(db, student_id, variant_id):
    changed = db.execute(
        "UPDATE student_variant_questions SET saved_at=COALESCE(NULLIF(saved_at,''),CURRENT_TIMESTAMP) "
        "WHERE id=? AND student_id=?", (variant_id, student_id)).rowcount
    if not changed:
        return None
    db.commit()
    return db.execute("SELECT saved_at FROM student_variant_questions WHERE id=? AND student_id=?",
                      (variant_id, student_id)).fetchone()["saved_at"]
