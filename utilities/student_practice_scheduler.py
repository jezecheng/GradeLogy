"""Owner-scoped spaced repetition for saved student practice variants."""

import hashlib
import json

from utilities import flashcards


MASTERED_INTERVAL_DAYS = flashcards.MATURE_INTERVAL_DAYS
MASTERY_MIN_SUCCESSES = 3
MASTERY_MIN_DAYS = 2
_STATE_COLUMNS = (
    "student_id,variant_id,state,step,interval_days,ease,due_at,reps,lapses,"
    "success_count,success_days,last_success_day,first_reviewed_at,last_reviewed_at,"
    "mastered_at,content_hash,updated_at"
)


def variant_content_hash(variant):
    """Fingerprint question content so edits restart rather than inherit mastery."""
    data = {key: variant.get(key) for key in (
        "subject", "title", "question_type", "tested_concepts_json", "stem", "answer", "solution")}
    return hashlib.sha256(json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()


def initial_state(content_hash=""):
    return {
        "state": "new", "step": 0, "interval_days": 0.0, "ease": flashcards.INITIAL_EASE,
        "due_at": None, "reps": 0, "lapses": 0, "success_count": 0,
        "success_days": 0, "last_success_day": None, "first_reviewed_at": None,
        "last_reviewed_at": None, "mastered_at": None, "content_hash": content_hash,
    }


def _day_key(now):
    # Beijing calendar day: same-day retries cannot satisfy multi-day mastery evidence.
    return (int(now) + 8 * 60 * 60) // flashcards.DAY_SECONDS


def transition(state, rating, now, content_hash, *, mastery_enabled=True,
               min_successes=MASTERY_MIN_SUCCESSES, min_days=MASTERY_MIN_DAYS,
               mature_interval_days=MASTERED_INTERVAL_DAYS):
    """Pure rating transition; AI verdicts are deliberately not accepted here."""
    if rating not in flashcards.RATINGS:
        raise ValueError("unsupported rating")
    now = int(now)
    previous = dict(state or initial_state(content_hash))
    reset_for_content_change = bool(
        previous.get("content_hash") and previous["content_hash"] != content_hash)
    if reset_for_content_change:
        previous = initial_state(content_hash)

    before_state = previous.get("state") or "new"
    scheduler_state = {
        "new": "new", "learning": "learning", "review": "review",
        "mastered": "review", "lapsed": "relearning",
    }.get(before_state, "new")
    scheduled = flashcards.schedule({
        "state": scheduler_state,
        "step": previous.get("step", 0),
        "interval_days": previous.get("interval_days", 0),
        "ease": previous.get("ease", flashcards.INITIAL_EASE),
    }, rating, now)

    state_after = "lapsed" if rating == "again" else (
        "review" if scheduled["state"] == "review" else "learning")
    success_count = int(previous.get("success_count") or 0)
    success_days = int(previous.get("success_days") or 0)
    last_success_day = previous.get("last_success_day")
    mastered_at = previous.get("mastered_at")
    if rating == "again":
        success_count = 0
        success_days = 0
        last_success_day = None
        mastered_at = None
    elif rating in ("good", "easy"):
        success_count += 1
        day = _day_key(now)
        if last_success_day != day:
            success_days += 1
            last_success_day = day

    is_mastered = (
        mastery_enabled
        and state_after == "review"
        and scheduled["interval_days"] >= mature_interval_days
        and success_count >= min_successes
        and success_days >= min_days
    )
    if is_mastered:
        state_after = "mastered"
        mastered_at = mastered_at or now

    result = {
        "state": state_after,
        "step": scheduled["step"],
        "interval_days": scheduled["interval_days"],
        "ease": scheduled["ease"],
        "due_at": scheduled["due_at"],
        "reps": int(previous.get("reps") or 0) + 1,
        "lapses": int(previous.get("lapses") or 0) + int(rating == "again"),
        "success_count": success_count,
        "success_days": success_days,
        "last_success_day": last_success_day,
        "first_reviewed_at": previous.get("first_reviewed_at") or now,
        "last_reviewed_at": now,
        "mastered_at": mastered_at,
        "content_hash": content_hash,
        "reset_for_content_change": reset_for_content_change,
        "state_before": before_state,
    }
    return result


def _begin_write(db):
    if db.in_transaction:
        db.execute("SAVEPOINT student_practice_scheduler_write")
        return False
    db.execute("BEGIN IMMEDIATE")
    return True


def _finish_write(db, owns_transaction, success):
    if owns_transaction:
        (db.commit if success else db.rollback)()
    elif success:
        db.execute("RELEASE SAVEPOINT student_practice_scheduler_write")
    else:
        db.execute("ROLLBACK TO SAVEPOINT student_practice_scheduler_write")
        db.execute("RELEASE SAVEPOINT student_practice_scheduler_write")


def review_variant(db, student_id, variant_id, rating, now, *, mastery_policy=None):
    """Persist one explicit self-rating and its owner-only audit row."""
    if (not isinstance(student_id, int) or isinstance(student_id, bool) or student_id < 1
            or not isinstance(variant_id, int) or isinstance(variant_id, bool) or variant_id < 1
            or rating not in flashcards.RATINGS
            or not isinstance(now, int) or isinstance(now, bool) or now < 0):
        return None
    owns_transaction = _begin_write(db)
    try:
        variant = db.execute(
            "SELECT id,subject,title,question_type,tested_concepts_json,stem,answer,solution "
            "FROM student_variant_questions WHERE id=? AND student_id=? "
            "AND COALESCE(saved_at,'')<>''",
            (variant_id, student_id),
        ).fetchone()
        if variant is None:
            _finish_write(db, owns_transaction, success=True)
            return None
        content_hash = variant_content_hash(dict(variant))
        row = db.execute(
            f"SELECT {_STATE_COLUMNS} FROM student_practice_variant_states "
            "WHERE student_id=? AND variant_id=?",
            (student_id, variant_id),
        ).fetchone()
        previous = dict(row) if row else initial_state(content_hash)
        result = transition(previous, rating, now, content_hash, **(mastery_policy or {}))
        db.execute(
            "INSERT INTO student_practice_variant_states"
            "(student_id,variant_id,state,step,interval_days,ease,due_at,reps,lapses,"
            "success_count,success_days,last_success_day,first_reviewed_at,last_reviewed_at,"
            "mastered_at,content_hash,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, ?,CURRENT_TIMESTAMP) "
            "ON CONFLICT(student_id,variant_id) DO UPDATE SET "
            "state=excluded.state,step=excluded.step,interval_days=excluded.interval_days,"
            "ease=excluded.ease,due_at=excluded.due_at,reps=excluded.reps,lapses=excluded.lapses,"
            "success_count=excluded.success_count,success_days=excluded.success_days,"
            "last_success_day=excluded.last_success_day,"
            "first_reviewed_at=excluded.first_reviewed_at,last_reviewed_at=excluded.last_reviewed_at,"
            "mastered_at=excluded.mastered_at,content_hash=excluded.content_hash,"
            "updated_at=CURRENT_TIMESTAMP",
            (student_id, variant_id, result["state"], result["step"], result["interval_days"],
             result["ease"], result["due_at"], result["reps"], result["lapses"],
             result["success_count"], result["success_days"], result["last_success_day"],
             result["first_reviewed_at"], result["last_reviewed_at"], result["mastered_at"],
             content_hash),
        )
        db.execute(
            "INSERT INTO student_practice_variant_reviews"
            "(student_id,variant_id,rating,state_before,state_after,interval_before,"
            "interval_after,content_hash,reviewed_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (student_id, variant_id, rating, result["state_before"], result["state"],
             float(previous.get("interval_days") or 0), result["interval_days"],
             content_hash, now),
        )
        _finish_write(db, owns_transaction, success=True)
        return result
    except BaseException:
        _finish_write(db, owns_transaction, success=False)
        raise


def state_counts(db, student_id, now):
    """Counts for this student's saved variants, including lazy new-state variants."""
    row = db.execute(
        "SELECT COUNT(*) AS total,"
        "SUM(CASE WHEN s.state IS NULL OR s.state<>'mastered' OR s.due_at IS NULL "
        "OR s.due_at<=? THEN 1 ELSE 0 END) AS active,"
        "SUM(CASE WHEN s.state='mastered' AND s.due_at>? THEN 1 ELSE 0 END) AS faded,"
        "SUM(CASE WHEN s.state='mastered' THEN 1 ELSE 0 END) AS mastered "
        "FROM student_variant_questions v LEFT JOIN student_practice_variant_states s "
        "ON s.student_id=v.student_id AND s.variant_id=v.id "
        "WHERE v.student_id=? AND v.saved_at<>''",
        (now, now, student_id),
    ).fetchone()
    return {key: int(row[key] or 0) for key in ("total", "active", "faded", "mastered")}
