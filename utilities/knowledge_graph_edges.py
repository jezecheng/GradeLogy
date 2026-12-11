"""Persistence rules for deleting and reversing knowledge-graph edges."""


def delete_edge(db, graph_id, edge_id):
    edge = db.execute(
        "SELECT e.*,s.name AS src_name,d.name AS dst_name FROM kg_edges e "
        "JOIN kg_nodes s ON s.id=e.src_id JOIN kg_nodes d ON d.id=e.dst_id "
        "WHERE e.id=? AND e.graph_id=?", (edge_id, graph_id)).fetchone()
    if not edge:
        return None
    db.execute("DELETE FROM kg_edges WHERE id=?", (edge_id,))
    db.execute("UPDATE knowledge_graphs SET updated_at=CURRENT_TIMESTAMP WHERE id=?",
               (graph_id,))
    db.commit()
    return edge


def reverse_prerequisite(db, graph_id, edge_id, *, prerequisite_reachable,
                         reverse_edge):
    """Reverse a prerequisite edge unless it creates a cycle; merge mirror edges."""
    edge = db.execute(
        "SELECT e.*,s.name AS src_name,d.name AS dst_name FROM kg_edges e "
        "JOIN kg_nodes s ON s.id=e.src_id JOIN kg_nodes d ON d.id=e.dst_id "
        "WHERE e.id=? AND e.graph_id=?", (edge_id, graph_id)).fetchone()
    if not edge:
        return {"state": "missing"}
    if edge["relation"] != "prerequisite":
        return {"state": "not_prerequisite", "edge": edge}
    mirror = db.execute(
        "SELECT id FROM kg_edges WHERE graph_id=? AND src_id=? AND dst_id=? "
        "AND relation='prerequisite' AND id<>?",
        (graph_id, edge["dst_id"], edge["src_id"], edge_id)).fetchone()
    if not mirror and prerequisite_reachable(
            db, graph_id, edge["src_id"], edge["dst_id"], exclude_edge_id=edge_id):
        return {"state": "cycle", "edge": edge}
    reverse_edge(db, graph_id, edge_id)
    db.execute("UPDATE knowledge_graphs SET updated_at=CURRENT_TIMESTAMP WHERE id=?",
               (graph_id,))
    db.commit()
    return {"state": "reversed", "edge": edge, "merged": bool(mirror)}
