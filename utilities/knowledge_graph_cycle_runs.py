"""Persistence workflows for prerequisite-cycle repair suggestions."""

import json


def apply_cycle_batch(db, graph_id, run, items, valid, rejected, *,
                      apply_suggestions, pending_status, applied_status):
    snapshot = apply_suggestions(db, graph_id, valid, commit=False)
    applied_edge_ids = {item["edge_id"] for item in valid}
    remaining = [item for item in items if item.get("edge_id") not in applied_edge_ids]
    status = applied_status if not remaining else pending_status
    saved_snapshot = run["snapshot"] or json.dumps(snapshot, ensure_ascii=False)
    db.execute(
        "UPDATE kg_cycle_runs SET status=?,suggestions=?,snapshot=?,"
        "applied_at=CURRENT_TIMESTAMP WHERE id=?",
        (status, json.dumps(remaining, ensure_ascii=False), saved_snapshot, run["id"]))
    db.commit()
    return {"status": status, "remaining": remaining,
            "applied_count": len(valid), "rejected_count": len(rejected)}


def rollback_cycle_run(db, graph_id, run_id, run, *, restore_snapshot,
                       applied_status, rolled_back_status):
    if run["status"] != applied_status or not run["snapshot"]:
        return {"state": "no_snapshot"}
    later = db.execute(
        "SELECT id FROM kg_cycle_runs WHERE graph_id=? AND id>? AND status=? LIMIT 1",
        (graph_id, run_id, applied_status)).fetchone()
    if later:
        return {"state": "superseded"}
    try:
        snapshot = json.loads(run["snapshot"])
    except (TypeError, ValueError):
        snapshot = {}
    try:
        restore_snapshot(db, graph_id, snapshot, commit=False)
    except ValueError as exc:
        db.rollback()
        return {"state": "rejected", "error": str(exc)}
    db.execute("UPDATE kg_cycle_runs SET status=? WHERE id=?",
               (rolled_back_status, run_id))
    db.commit()
    return {"state": "rolled_back"}
