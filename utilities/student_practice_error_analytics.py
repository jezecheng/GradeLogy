"""Privacy-safe aggregate analytics for confirmed student practice errors."""

import json


_MAX_WINDOW_DAYS = 365
_MAX_LABEL_LENGTH = 120
DEFAULT_WINDOW_DAYS = 30


def _positive_integer(value, name, *, maximum=None):
    if (not isinstance(value, int) or isinstance(value, bool) or value < 1
            or (maximum is not None and value > maximum)):
        bound = f" between 1 and {maximum}" if maximum is not None else ""
        raise ValueError(f"{name} must be a positive integer{bound}")


def _filter_text(value, name):
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value.strip()


def _label(value, *, fallback="unknown"):
    """Return a bounded, printable aggregation label or its safe fallback."""
    if not isinstance(value, str):
        return fallback
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        return fallback
    value = " ".join(value.split())
    if not value or len(value) > _MAX_LABEL_LENGTH:
        return fallback
    return value


def _concept_labels(raw_json):
    try:
        values = json.loads(raw_json or "[]")
    except (TypeError, ValueError):
        return ()
    if not isinstance(values, list):
        return ()

    labels = set()
    for value in values:
        if isinstance(value, dict):
            value = value.get("name", value.get("label", value.get("concept")))
        label = _label(value, fallback="")
        if label:
            labels.add(label)
    return labels


def _distribution(counts):
    return [
        {"label": label, "count": count}
        for label, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def summary(db, student_id, *, subject="", question_type="",
            window_days=DEFAULT_WINDOW_DAYS,
            minimum_samples=3):
    """Summarize confirmed errors for one student without returning answer text.

    Pending events are reported separately, while only confirmed events contribute
    to sample counts or distributions. All filters, including the time window,
    apply equally to both counts.
    """
    _positive_integer(window_days, "window_days", maximum=_MAX_WINDOW_DAYS)
    _positive_integer(minimum_samples, "minimum_samples")
    subject = _filter_text(subject, "subject")
    question_type = _filter_text(question_type, "question_type")

    filters = ["student_id=?", "created_at>=datetime('now', ?)"]
    parameters = [student_id, f"-{window_days} days"]
    if subject:
        filters.append("subject=?")
        parameters.append(subject)
    if question_type:
        filters.append("question_type=?")
        parameters.append(question_type)
    where = " AND ".join(filters)

    rows = db.execute(
        "SELECT category,concepts_json,question_type,subject "
        f"FROM student_practice_error_events WHERE {where} AND status='confirmed'",
        tuple(parameters),
    ).fetchall()
    pending_count = db.execute(
        f"SELECT COUNT(*) FROM student_practice_error_events WHERE {where} AND status='pending'",
        tuple(parameters),
    ).fetchone()[0]

    sample_count = len(rows)
    data_sufficient = sample_count >= minimum_samples
    result = {
        "sample_count": sample_count,
        "minimum_samples": minimum_samples,
        "data_sufficient": data_sufficient,
        "category_counts": [],
        "concept_counts": [],
        "question_type_counts": [],
        "subject_counts": [],
        "pending_count": pending_count,
        "window_days": window_days,
    }
    if not data_sufficient:
        return result

    category_counts = {}
    concept_counts = {}
    question_type_counts = {}
    subject_counts = {}
    for row in rows:
        category = _label(row["category"], fallback="other")
        category_counts[category] = category_counts.get(category, 0) + 1
        question_label = _label(row["question_type"])
        question_type_counts[question_label] = question_type_counts.get(question_label, 0) + 1
        subject_label = _label(row["subject"])
        subject_counts[subject_label] = subject_counts.get(subject_label, 0) + 1
        for concept in _concept_labels(row["concepts_json"]):
            concept_counts[concept] = concept_counts.get(concept, 0) + 1

    result.update({
        "category_counts": _distribution(category_counts),
        "concept_counts": _distribution(concept_counts),
        "question_type_counts": _distribution(question_type_counts),
        "subject_counts": _distribution(subject_counts),
    })
    return result
