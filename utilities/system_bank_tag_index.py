"""Reconcile normalized tag-index rows from published system-bank questions."""


def reconcile(db):
    """Backfill tag IDs and derived counts/co-occurrence from persisted links."""
    from utilities import tags as tag_index

    for row in db.execute(
            "SELECT DISTINCT t.tag,t.category FROM system_bank_question_tags t "
            "JOIN system_bank_questions q ON q.id=t.question_id "
            "JOIN system_bank_papers p ON p.id=q.paper_id "
            "WHERE p.workflow_status='ready'"):
        tag_index.get_or_create_tag(db, row["tag"], row["category"] or "knowledge")
    db.execute(
        "UPDATE system_bank_question_tags SET tag_id=(SELECT id FROM tags "
        "WHERE tags.tag=system_bank_question_tags.tag) WHERE tag_id=0")
    tag_index.reconcile_published_tag_refs(db)
    tag_index.rebuild_tag_cooccurrence(db)
