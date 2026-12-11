"""Persistence workflows for applying and rolling back graph audit results."""

import json


def apply_audit_run(db, graph_id, audit, *, apply_suggestions, pending_status,
                    applied_status):
    if audit["status"] != pending_status:
        return {"state": "processed"}
    try:
        suggestions = json.loads(audit["suggestions"] or "[]")
    except (TypeError, ValueError):
        suggestions = []
    if not suggestions:
        return {"state": "empty"}
    snapshot = apply_suggestions(db, graph_id, suggestions, commit=False)
    db.execute(
        "UPDATE kg_audits SET status=?,snapshot=?,applied_at=CURRENT_TIMESTAMP "
        "WHERE id=?",
        (applied_status, json.dumps(snapshot, ensure_ascii=False), audit["id"]))
    db.commit()
    return {"state": "applied", "count": len(suggestions)}


def rollback_audit_run(db, graph_id, audit_id, audit, *, restore_snapshot,
                       applied_status, rolled_back_status):
    if audit["status"] != applied_status or not audit["snapshot"]:
        return {"state": "no_snapshot"}
    later = db.execute(
        "SELECT id FROM kg_audits WHERE graph_id=? AND id>? AND status=? LIMIT 1",
        (graph_id, audit_id, applied_status)).fetchone()
    if later:
        return {"state": "superseded"}
    try:
        snapshot = json.loads(audit["snapshot"])
    except (TypeError, ValueError):
        snapshot = {}
    try:
        restore_snapshot(db, graph_id, snapshot, commit=False)
    except ValueError as exc:
        db.rollback()
        return {"state": "rejected", "error": str(exc)}
    db.execute("UPDATE kg_audits SET status=? WHERE id=?",
               (rolled_back_status, audit_id))
    db.commit()
    return {"state": "rolled_back"}
