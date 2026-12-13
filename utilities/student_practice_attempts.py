"""Owner-scoped persistence for attempts to answer saved student variants."""

import hashlib
import json
import math
import sqlite3


_STATUSES = {"queued", "running", "completed", "failed"}
_VERDICTS = {"", "correct", "partially_correct", "incorrect", "uncertain"}
_SUMMARY_COLUMNS = (
    "id,variant_id,status,verdict,confidence,score,feedback_json,error_code,answer_text,"
    "created_at,started_at,completed_at"
)


def _row_dict(row, cursor):
    if row is None:
        return None
    if isinstance(row, sqlite3.Row):
        return dict(row)
    if isinstance(row, dict):
        return row
    return dict(zip((column[0] for column in cursor.description), row))


def _safe_summary(row):
    if row is None:
        return None
    answer_text = row.get("answer_text", "") if isinstance(row, dict) else row["answer_text"]

    def redact(value):
        if not answer_text:
            return value
        if isinstance(value, str):
            return value.replace(answer_text, "[redacted]")
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, dict):
            return {redact(key): redact(item) for key, item in value.items()}
        return value

    try:
        feedback = json.loads(row["feedback_json"] or "null")
    except (TypeError, ValueError):
        feedback = None
    return {
        "id": row["id"],
        "variant_id": row["variant_id"],
        "status": row["status"],
        "verdict": row["verdict"],
        "confidence": row["confidence"],
        "score": row["score"],
        "feedback": redact(feedback),
        "error_code": redact(row["error_code"]),
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "completed_at": row["completed_at"],
    }


def _valid_positive_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _request_hash(variant_id, answer_text):
    payload = f"{variant_id}\0{answer_text}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _begin_write(db):
    """Acquire SQLite's writer lock, nesting safely inside caller transactions."""
    if db.in_transaction:
        db.execute("SAVEPOINT student_practice_attempt_write")
        return False
    db.execute("BEGIN IMMEDIATE")
    return True


def _finish_write(db, owns_transaction, *, success):
    if owns_transaction:
        (db.commit if success else db.rollback)()
    elif success:
        db.execute("RELEASE SAVEPOINT student_practice_attempt_write")
    else:
        db.execute("ROLLBACK TO SAVEPOINT student_practice_attempt_write")
        db.execute("RELEASE SAVEPOINT student_practice_attempt_write")


def _validate_result(result):
    if not isinstance(result, dict):
        raise ValueError("result must be a dict")
    allowed = {"verdict", "confidence", "score", "feedback", "matched_points",
               "missed_points", "possible_error"}
    if set(result) - allowed:
        raise ValueError("result contains unsupported fields")
    verdict = result.get("verdict", "")
    confidence = result.get("confidence")
    score = result.get("score")
    if verdict is None:
        verdict = ""
    if not isinstance(verdict, str) or verdict not in _VERDICTS:
        raise ValueError("unsupported verdict")
    if confidence is not None and (
            isinstance(confidence, bool) or not isinstance(confidence, (int, float))
            or not math.isfinite(confidence) or not 0 <= confidence <= 1):
        raise ValueError("confidence must be between 0 and 1")
    if score is not None and (
            isinstance(score, bool) or not isinstance(score, (int, float))
            or not math.isfinite(score) or not 0 <= score <= 100):
        raise ValueError("score must be between 0 and 100")
    feedback = result.get("feedback", "")
    possible_error = result.get("possible_error", "")
    points = {name: result.get(name, []) for name in ("matched_points", "missed_points")}
    if not isinstance(feedback, str) or len(feedback) > 1200:
        raise ValueError("feedback must be a bounded string")
    if not isinstance(possible_error, str) or len(possible_error) > 240:
        raise ValueError("possible_error must be a bounded string")
    for values in points.values():
        if (not isinstance(values, list) or len(values) > 6
                or any(not isinstance(value, str) or len(value) > 160 for value in values)):
            raise ValueError("points must be bounded string lists")
    try:
        feedback_json = json.dumps({
            "feedback": feedback,
            "matched_points": points["matched_points"],
            "missed_points": points["missed_points"],
            "possible_error": possible_error,
        }, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("feedback must be JSON serializable") from exc
    return verdict, confidence, score, feedback_json


def create_attempt(db, student_id, variant_id, idempotency_key, answer_text):
    """Create or retrieve an attempt, enforcing ownership, idempotency and quotas."""
    if (not _valid_positive_id(student_id) or not _valid_positive_id(variant_id)
            or not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 80
            or not idempotency_key.strip() or not isinstance(answer_text, str)):
        return {"outcome": "invalid", "attempt": None}
    idempotency_key = idempotency_key.strip()
    answer_text = answer_text.strip()
    if not answer_text or len(answer_text) > 8000:
        return {"outcome": "invalid", "attempt": None}

    request_hash = _request_hash(variant_id, answer_text)
    owns_transaction = _begin_write(db)
    try:
        variant = db.execute(
            "SELECT id FROM student_variant_questions "
            "WHERE id=? AND student_id=? AND COALESCE(saved_at,'')<>''",
            (variant_id, student_id)).fetchone()
        if variant is None:
            _finish_write(db, owns_transaction, success=False)
            return {"outcome": "not_found", "attempt": None}

        existing_cursor = db.execute(
            f"SELECT {_SUMMARY_COLUMNS},request_hash FROM student_variant_attempts "
            "WHERE student_id=? AND idempotency_key=?",
            (student_id, idempotency_key))
        existing = _row_dict(existing_cursor.fetchone(), existing_cursor)
        if existing is not None:
            outcome = "existing" if existing["request_hash"] == request_hash else "conflict"
            summary = _safe_summary(existing) if outcome == "existing" else None
            _finish_write(db, owns_transaction, success=True)
            return {"outcome": outcome, "attempt": summary}

        per_day = db.execute(
            "SELECT COUNT(*) FROM student_variant_attempts WHERE student_id=? "
            "AND created_at>=datetime('now','-1 day')", (student_id,)).fetchone()[0]
        per_variant_hour = db.execute(
            "SELECT COUNT(*) FROM student_variant_attempts WHERE student_id=? AND variant_id=? "
            "AND created_at>=datetime('now','-1 hour')", (student_id, variant_id)).fetchone()[0]
        if per_day >= 50 or per_variant_hour >= 5:
            _finish_write(db, owns_transaction, success=False)
            return {"outcome": "rate_limited", "attempt": None}

        cursor = db.execute(
            "INSERT INTO student_variant_attempts "
            "(student_id,variant_id,idempotency_key,request_hash,answer_text) "
            "VALUES(?,?,?,?,?)",
            (student_id, variant_id, idempotency_key, request_hash, answer_text))
        summary_cursor = db.execute(
            f"SELECT {_SUMMARY_COLUMNS} FROM student_variant_attempts WHERE id=?",
            (cursor.lastrowid,))
        summary = _safe_summary(_row_dict(summary_cursor.fetchone(), summary_cursor))
        _finish_write(db, owns_transaction, success=True)
        return {"outcome": "created", "attempt": summary}
    except BaseException:
        _finish_write(db, owns_transaction, success=False)
        raise


def get_attempt(db, student_id, attempt_id):
    """Return an attempt only when it belongs to the requesting student."""
    if not _valid_positive_id(student_id) or not _valid_positive_id(attempt_id):
        return None
    cursor = db.execute(
        f"SELECT {_SUMMARY_COLUMNS} FROM student_variant_attempts WHERE id=? AND student_id=?",
        (attempt_id, student_id))
    return _safe_summary(_row_dict(cursor.fetchone(), cursor))


def _transition(db, attempt_id, sql, params):
    if not _valid_positive_id(attempt_id):
        return False
    owns_transaction = _begin_write(db)
    try:
        cursor = db.execute(sql, (*params, attempt_id))
        changed = cursor.rowcount == 1
        _finish_write(db, owns_transaction, success=True)
        return changed
    except BaseException:
        _finish_write(db, owns_transaction, success=False)
        raise


def mark_running(db, attempt_id):
    """Move a queued attempt to running exactly once."""
    return _transition(
        db, attempt_id,
        "UPDATE student_variant_attempts SET status='running',started_at=CURRENT_TIMESTAMP "
        "WHERE id=? AND status='queued'", ())


def mark_completed(db, attempt_id, result):
    """Complete a running attempt with a bounded, serializable grading result."""
    verdict, confidence, score, feedback_json = _validate_result(result)
    return _transition(
        db, attempt_id,
        "UPDATE student_variant_attempts SET status='completed',verdict=?,confidence=?,score=?,"
        "feedback_json=?,error_code='',completed_at=CURRENT_TIMESTAMP "
        "WHERE id=? AND status='running'",
        (verdict, confidence, score, feedback_json))


def mark_failed(db, attempt_id, error_code):
    """Fail a queued/running attempt without persisting a raw provider error."""
    if not isinstance(error_code, str) or not error_code or len(error_code) > 120:
        raise ValueError("error_code must contain 1 to 120 characters")
    return _transition(
        db, attempt_id,
        "UPDATE student_variant_attempts SET status='failed',error_code=?,"
        "completed_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('queued','running')",
        (error_code,))


def set_operation_id(db, attempt_id, operation_id):
    """Attach an operation id while the attempt is queued or running."""
    if operation_id is not None and not _valid_positive_id(operation_id):
        raise ValueError("operation_id must be a positive integer or None")
    return _transition(
        db, attempt_id,
        "UPDATE student_variant_attempts SET operation_id=? "
        "WHERE (operation_id IS NULL OR operation_id=?) AND id=?",
        (operation_id, operation_id))


def latest_attempt_summaries(db, student_id, variant_ids):
    """Return each requested variant's latest attempt for this student only."""
    if not variant_ids:
        return {}
    if not _valid_positive_id(student_id):
        return {}
    ids = list(dict.fromkeys(
        variant_id for variant_id in variant_ids if _valid_positive_id(variant_id)))
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    cursor = db.execute(
        f"SELECT {_SUMMARY_COLUMNS} FROM student_variant_attempts AS attempt "
        "WHERE attempt.student_id=? AND attempt.variant_id IN (" + placeholders + ") "
        "AND attempt.id=(SELECT latest.id FROM student_variant_attempts AS latest "
        "WHERE latest.student_id=attempt.student_id AND latest.variant_id=attempt.variant_id "
        "ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)",
        (student_id, *ids))
    summaries = {}
    for raw_row in cursor.fetchall():
        row = _row_dict(raw_row, cursor)
        summaries[row["variant_id"]] = _safe_summary(row)
    return summaries
