"""Course-scoped tag-to-knowledge-graph binding queries and persistence."""


def course_graph_ids(db, course_id):
    return [row["graph_id"] for row in db.execute(
        "SELECT graph_id FROM course_knowledge_graphs WHERE course_id=?", (course_id,))]


def course_nodes(db, course_id):
    graph_ids = course_graph_ids(db, course_id)
    if not graph_ids:
        return []
    placeholders = ",".join("?" * len(graph_ids))
    return db.execute(
        f"SELECT id,graph_id,name,definition FROM kg_nodes WHERE graph_id IN ({placeholders}) "
        "ORDER BY name", graph_ids).fetchall()


def course_tags(db, course_id):
    return db.execute(
        "SELECT qt.tag,COUNT(*) AS n_questions,COUNT(DISTINCT l.id) AS n_lectures "
        "FROM question_tags qt JOIN lectures l ON l.id=qt.lecture_id "
        "WHERE l.course_id=? GROUP BY qt.tag ORDER BY n_questions DESC,qt.tag",
        (course_id,)).fetchall()


def sync_weak_points(db, course_id, tag, node):
    db.execute(
        "UPDATE student_weak_points SET graph_id=?,node_id=?,node_name=?,definition=? "
        "WHERE course_id=? AND tag=?",
        (node["graph_id"], node["id"], node["name"], node["definition"] or "",
         course_id, tag))


def binding_page_data(db, course, *, get_links, match_node):
    course_id = course["id"]
    graphs = db.execute(
        "SELECT id,name,subject FROM knowledge_graphs WHERE id IN "
        "(SELECT graph_id FROM course_knowledge_graphs WHERE course_id=?) "
        "ORDER BY subject,name COLLATE NOCASE", (course_id,)).fetchall()
    nodes = course_nodes(db, course_id)
    name_to_node = {node["name"]: node for node in nodes}
    node_by_id = {node["id"]: node for node in nodes}
    links = get_links(db, course_id)
    rows = []
    for tag_row in course_tags(db, course_id):
        auto_node, auto_type = match_node(nodes, name_to_node, tag_row["tag"])
        link = links.get(tag_row["tag"])
        bound = node_by_id.get(link["node_id"]) if link else None
        rows.append({
            "tag": tag_row["tag"], "n_questions": tag_row["n_questions"],
            "n_lectures": tag_row["n_lectures"], "auto_node": auto_node,
            "auto_type": auto_type, "bound_node_id": bound["id"] if bound else 0,
            "effective_node": bound or auto_node, "effective_is_manual": bool(bound),
        })
    nodes_by_graph = {}
    for node in nodes:
        nodes_by_graph.setdefault(node["graph_id"], []).append(node)
    return {"graphs": graphs, "nodes_by_graph": nodes_by_graph, "rows": rows,
            "unmatched": sum(not row["effective_node"] for row in rows)}


def save_course_tag_links(db, course_id, tag_values, node_values, user_id):
    node_by_id = {node["id"]: node for node in course_nodes(db, course_id)}
    valid_tags = {row["tag"] for row in course_tags(db, course_id)}
    saved = removed = skipped = 0
    for raw_tag, raw_node in zip(tag_values, node_values):
        tag = (raw_tag or "").strip()
        if tag not in valid_tags:
            continue
        try:
            node_id = int(raw_node)
        except (TypeError, ValueError):
            node_id = 0
        if not node_id:
            removed += db.execute(
                "DELETE FROM tag_node_links WHERE course_id=? AND tag=?",
                (course_id, tag)).rowcount
            continue
        node = node_by_id.get(node_id)
        if not node:
            skipped += 1
            continue
        db.execute(
            "INSERT INTO tag_node_links(course_id,tag,graph_id,node_id,created_by) "
            "VALUES(?,?,?,?,?) ON CONFLICT(course_id,tag) DO UPDATE SET "
            "graph_id=excluded.graph_id,node_id=excluded.node_id,created_by=excluded.created_by",
            (course_id, tag, node["graph_id"], node["id"], user_id))
        sync_weak_points(db, course_id, tag, node)
        saved += 1
    db.commit()
    return {"saved": saved, "removed": removed, "skipped": skipped}
