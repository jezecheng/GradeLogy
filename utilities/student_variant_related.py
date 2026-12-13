"""Read-only lookups for related saved student variants and system questions."""

from utilities import student_wrong_question_similarity
from utilities.student_variant_types import QUESTION_TYPE_LABELS


def related_saved_variants(db, student_id, variant_id, *, make_url):
    """Return saved siblings for a variant owned by the requesting student.

    Only public question metadata is selected so answer and solution fields can
    never be included in this response.
    """
    target = db.execute(
        "SELECT source_type,source_record_id FROM student_variant_questions "
        "WHERE id=? AND student_id=? AND saved_at<>''",
        (variant_id, student_id),
    ).fetchone()
    if target is None:
        return None

    source_type = target["source_type"]
    source_record_id = target["source_record_id"]
    rows = db.execute(
        "SELECT id,title,question_type,stem FROM student_variant_questions "
        "WHERE student_id=? AND source_type=? AND source_record_id=? "
        "AND id<>? AND saved_at<>'' ORDER BY saved_at DESC,id DESC LIMIT 12",
        (student_id, source_type, source_record_id, variant_id),
    ).fetchall()

    related = []
    for row in rows:
        question_type = row["question_type"]
        related.append({
            "id": row["id"],
            "title": row["title"],
            "question_type": question_type,
            "question_type_label": QUESTION_TYPE_LABELS.get(
                question_type, "题型待标注"),
            "stem": row["stem"],
            "url": make_url(row["id"], source_type, source_record_id),
        })

    return {
        "source_type": source_type,
        "source_record_id": source_record_id,
        "related_variants": related,
    }


def related_system_questions(db, source_type, authorized_card, *, make_url):
    """Delegate to the existing rule-based matcher without side effects."""
    return student_wrong_question_similarity.find_similar(
        db, source_type, authorized_card, make_url=make_url)
