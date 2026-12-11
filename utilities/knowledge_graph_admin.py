"""Persistence and filesystem cleanup for knowledge-graph lifecycle actions."""

import os
import shutil


def update_metadata(db, graph_id, name, description):
    db.execute(
        "UPDATE knowledge_graphs SET name=?,description=?,"
        "updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (name, description, graph_id))
    db.commit()


def delete_graph(db, graph_id, upload_root):
    """Delete all graph-scoped rows atomically, then remove its upload folder."""
    db.execute("DELETE FROM kg_audits WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM kg_category_maps WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM kg_relevance_runs WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM kg_cycle_runs WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM kg_members WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM kg_chunks WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM kg_edges WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM student_manual_question_nodes WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM student_weak_points WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM kg_nodes WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM kg_materials WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM course_knowledge_graphs WHERE graph_id=?", (graph_id,))
    db.execute("DELETE FROM knowledge_graphs WHERE id=?", (graph_id,))
    db.commit()
    shutil.rmtree(os.path.join(upload_root, "kg", str(graph_id)), ignore_errors=True)
