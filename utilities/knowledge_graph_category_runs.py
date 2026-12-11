"""Persistence workflows for graph category-map application and rollback."""

import json


def apply_category_map(db, graph_id, record, chosen, skipped, *,
                       apply_mappings, applied_status):
    try:
        rejected = json.loads(record["rejected"] or "[]")
    except (TypeError, ValueError):
        rejected = []
    snapshot = apply_mappings(db, graph_id, chosen, commit=False)
    db.execute(
        "UPDATE kg_category_maps SET status=?,snapshot=?,mappings=?,rejected=?,"
        "applied_at=CURRENT_TIMESTAMP WHERE id=?",
        (applied_status, json.dumps(snapshot, ensure_ascii=False),
         json.dumps(chosen, ensure_ascii=False),
         json.dumps(rejected + skipped, ensure_ascii=False), record["id"]))
    db.commit()
    return {"applied_count": len(chosen), "skipped_count": len(skipped)}


def rollback_category_map(db, graph_id, map_id, record, *, restore_snapshot,
                          applied_status, rolled_back_status):
    if record["status"] != applied_status or not record["snapshot"]:
        return {"state": "no_snapshot"}
    later = db.execute(
        "SELECT id FROM kg_category_maps WHERE graph_id=? AND id>? AND status=? LIMIT 1",
        (graph_id, map_id, applied_status)).fetchone()
    if later:
        return {"state": "superseded"}
    try:
        snapshot = json.loads(record["snapshot"])
    except (TypeError, ValueError):
        snapshot = {}
    try:
        restore_snapshot(db, graph_id, snapshot, commit=False)
    except ValueError as exc:
        db.rollback()
        return {"state": "rejected", "error": str(exc)}
    db.execute("UPDATE kg_category_maps SET status=? WHERE id=?",
               (rolled_back_status, map_id))
    db.commit()
    return {"state": "rolled_back"}
