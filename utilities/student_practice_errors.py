"""Owner-scoped service for reviewing possible errors in saved-variant practice."""

from __future__ import annotations

import json


ERROR_CATEGORIES = frozenset({
    "unclassified", "concept_gap", "misread", "method", "calculation",
    "language", "careless", "other",
})
_CONFIRM_CATEGORIES = ERROR_CATEGORIES - {"unclassified"}
_MAX_STUDENT_TEXT_LENGTH = 500
_EVENT_COLUMNS = (
    "id,student_id,attempt_id,variant_id,subject,question_type,concepts_json,"
    "source_type,source_record_id,category,candidate_text,student_text,status,"
    "created_at,updated_at,confirmed_at,dismissed_at"
)


def _valid_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _begin_write(db):
    """Use a savepoint when called from a larger transaction."""
    if db.in_transaction:
        db.execute("SAVEPOINT student_practice_error_write")
        return False
    db.execute("BEGIN IMMEDIATE")
    return True


def _finish_write(db, owns_transaction, *, success):
    if owns_transaction:
        (db.commit if success else db.rollback)()
    elif success:
        db.execute("RELEASE SAVEPOINT student_practice_error_write")
    else:
        db.execute("ROLLBACK TO SAVEPOINT student_practice_error_write")
        db.execute("RELEASE SAVEPOINT student_practice_error_write")


def _safe_event(row):
    if row is None:
        return None
    try:
        concepts = json.loads(row["concepts_json"] or "[]")
    except (TypeError, ValueError):
        concepts = []
    if not isinstance(concepts, list):
        concepts = []
    return {
        "id": row["id"],
        "attempt_id": row["attempt_id"],
        "variant_id": row["variant_id"],
        "subject": row["subject"],
        "question_type": row["question_type"],
        "concepts": concepts,
        "source_type": row["source_type"],
        "source_record_id": row["source_record_id"],
        "category": row["category"],
        "candidate_text": row["candidate_text"],
        "student_text": row["student_text"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "confirmed_at": row["confirmed_at"],
        "dismissed_at": row["dismissed_at"],
    }


def _read_event(db, student_id, event_id):
    row = db.execute(
        f"SELECT {_EVENT_COLUMNS} FROM student_practice_error_events "
        "WHERE student_id=? AND id=?",
        (student_id, event_id),
    ).fetchone()
    return _safe_event(row)


def create_candidate(db, student_id, attempt_id):
    """Create one pending review event for an owned, completed incorrect attempt."""
    if not _valid_id(student_id) or not _valid_id(attempt_id):
        return None

    owns_transaction = _begin_write(db)
    try:
        row = db.execute(
            "SELECT a.id AS attempt_id,a.variant_id,a.status,a.verdict,a.feedback_json,"
            "a.answer_text,v.subject,v.question_type,v.tested_concepts_json,"
            "v.source_type,v.source_record_id "
            "FROM student_variant_attempts AS a "
            "JOIN student_variant_questions AS v ON v.id=a.variant_id "
            "AND v.student_id=a.student_id "
            "WHERE a.id=? AND a.student_id=?",
            (attempt_id, student_id),
        ).fetchone()
        if (row is None or row["status"] != "completed"
                or row["verdict"] not in ("partially_correct", "incorrect")):
            _finish_write(db, owns_transaction, success=True)
            return None

        try:
            feedback = json.loads(row["feedback_json"] or "{}")
        except (TypeError, ValueError):
            feedback = {}
        possible_error = feedback.get("possible_error") if isinstance(feedback, dict) else None
        candidate_text = possible_error.strip() if isinstance(possible_error, str) else ""
        answer_text = row["answer_text"]
        if candidate_text and isinstance(answer_text, str) and answer_text:
            candidate_text = candidate_text.replace(answer_text, "[已隐藏作答]")

        try:
            concepts = json.loads(row["tested_concepts_json"] or "[]")
        except (TypeError, ValueError):
            concepts = []
        if not isinstance(concepts, list):
            concepts = []
        concepts_json = json.dumps(concepts, ensure_ascii=False)

        db.execute(
            "INSERT OR IGNORE INTO student_practice_error_events "
            "(student_id,attempt_id,variant_id,subject,question_type,concepts_json,"
            "source_type,source_record_id,category,candidate_text,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,? ,?,'pending',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
            (student_id, row["attempt_id"], row["variant_id"], row["subject"],
             row["question_type"], concepts_json, row["source_type"],
             row["source_record_id"], "unclassified", candidate_text),
        )
        event_row = db.execute(
            f"SELECT {_EVENT_COLUMNS} FROM student_practice_error_events "
            "WHERE student_id=? AND attempt_id=?",
            (student_id, attempt_id),
        ).fetchone()
        event = _safe_event(event_row)
        _finish_write(db, owns_transaction, success=True)
        return event
    except BaseException:
        _finish_write(db, owns_transaction, success=False)
        raise


def get_event(db, student_id, event_id):
    """Return a safe event dictionary only to its owner."""
    if not _valid_id(student_id) or not _valid_id(event_id):
        return None
    return _read_event(db, student_id, event_id)


def review_event(db, student_id, event_id, action, *, category=None, student_text=None):
    """Confirm or dismiss an event; dismissed events are terminal."""
    if (not _valid_id(student_id) or not _valid_id(event_id)
            or action not in ("confirm", "dismiss")):
        return None
    if category is not None and (
            not isinstance(category, str) or category not in ERROR_CATEGORIES):
        return None
    if (student_text is not None and
            (not isinstance(student_text, str) or len(student_text) > _MAX_STUDENT_TEXT_LENGTH)):
        return None
    if action == "confirm" and (
            not isinstance(category, str) or category not in _CONFIRM_CATEGORIES):
        return None

    owns_transaction = _begin_write(db)
    try:
        current = _read_event(db, student_id, event_id)
        if current is None or current["status"] == "dismissed":
            _finish_write(db, owns_transaction, success=True)
            return None
        if action == "confirm" and not current["candidate_text"].strip() and not (
                student_text or "").strip():
            _finish_write(db, owns_transaction, success=True)
            return None

        if action == "confirm":
            db.execute(
                "UPDATE student_practice_error_events SET category=?,student_text=?,"
                "status='confirmed',updated_at=CURRENT_TIMESTAMP,"
                "confirmed_at=CURRENT_TIMESTAMP,dismissed_at=NULL "
                "WHERE id=? AND student_id=? AND status IN ('pending','confirmed')",
                (category, student_text or "", event_id, student_id),
            )
        else:
            db.execute(
                "UPDATE student_practice_error_events SET status='dismissed',"
                "updated_at=CURRENT_TIMESTAMP,dismissed_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND student_id=? AND status IN ('pending','confirmed')",
                (event_id, student_id),
            )
        event = _read_event(db, student_id, event_id)
        _finish_write(db, owns_transaction, success=True)
        return event
    except BaseException:
        _finish_write(db, owns_transaction, success=False)
        raise


def list_events(db, student_id, *, status=None, subject=None, question_type=None):
    """List safe event fields for one student, with optional exact-match filters."""
    if not _valid_id(student_id):
        return []
    if status is not None and status not in ("pending", "confirmed", "dismissed"):
        return []
    clauses = ["student_id=?"]
    params = [student_id]
    for column, value in (("status", status), ("subject", subject),
                          ("question_type", question_type)):
        if value is not None:
            if not isinstance(value, str):
                return []
            clauses.append(f"{column}=?")
            params.append(value)
    rows = db.execute(
        f"SELECT {_EVENT_COLUMNS} FROM student_practice_error_events WHERE "
        + " AND ".join(clauses) + " ORDER BY created_at DESC,id DESC",
        params,
    ).fetchall()
    return [_safe_event(row) for row in rows]


def list_recent_confirmed_events(db, student_id, *, limit=20):
    """Return a bounded recent confirmed-error list for follow-on personal actions."""
    if (not _valid_id(student_id) or not isinstance(limit, int)
            or isinstance(limit, bool) or not 1 <= limit <= 100):
        return []
    rows = db.execute(
        "SELECT e.id,v.title FROM student_practice_error_events e "
        "JOIN student_variant_questions v ON v.id=e.variant_id AND v.student_id=e.student_id "
        "WHERE e.student_id=? AND e.status='confirmed' "
        "ORDER BY e.confirmed_at DESC,e.id DESC LIMIT ?",
        (student_id, limit),
    ).fetchall()
    result = []
    for row in rows:
        event = _read_event(db, student_id, row["id"])
        if event is not None:
            event["variant_title"] = row["title"] or "个人练习题"
            result.append(event)
    return result
