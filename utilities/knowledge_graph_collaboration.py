"""Persistence operations for knowledge-graph teacher collaborators."""


def upsert_member(db, graph_id, owner_id, user_id, role):
    user = db.execute(
        "SELECT id,display_name FROM users WHERE id=? AND role='teacher' AND active=1",
        (user_id,)).fetchone()
    if not user:
        return {"state": "invalid_user"}
    if user_id == owner_id:
        return {"state": "owner"}
    db.execute(
        "INSERT INTO kg_members(graph_id,user_id,role) VALUES(?,?,?) "
        "ON CONFLICT(graph_id,user_id) DO UPDATE SET role=excluded.role",
        (graph_id, user_id, role))
    db.commit()
    return {"state": "saved", "user": user}


def remove_member(db, graph_id, user_id):
    db.execute("DELETE FROM kg_members WHERE graph_id=? AND user_id=?", (graph_id, user_id))
    db.commit()
