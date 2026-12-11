"""Read model for course-scoped student outcomes across graph concepts."""


def heatmap_data(db, graph_id, course_id, *, require_course_access, normalize_tag):
    total_nodes = db.execute(
        "SELECT COUNT(*) FROM kg_nodes WHERE graph_id=?", (graph_id,)).fetchone()[0]
    if not course_id:
        return {"nodes": {}, "course_name": "",
                "stats": {"covered_nodes": 0, "total_nodes": total_nodes}}

    require_course_access(course_id)
    linked = db.execute(
        "SELECT 1 FROM course_knowledge_graphs WHERE course_id=? AND graph_id=?",
        (course_id, graph_id)).fetchone()
    if not linked:
        return {"nodes": {}, "course_name": "",
                "stats": {"covered_nodes": 0, "total_nodes": total_nodes},
                "error": "该课程未关联此知识图谱"}

    course = db.execute("SELECT name FROM courses WHERE id=?", (course_id,)).fetchone()
    course_name = course["name"] if course else ""
    nodes = db.execute(
        "SELECT id,name,normalized FROM kg_nodes WHERE graph_id=?", (graph_id,)).fetchall()
    node_by_normalized = {row["normalized"]: row["id"] for row in nodes}
    node_by_name = {row["name"]: row["id"] for row in nodes}
    rows = db.execute("""
        SELECT qt.tag,q.verdict,l.title AS lecture_title
        FROM question_tags qt
        JOIN lectures l ON l.id=qt.lecture_id
        JOIN submissions s ON s.lecture_id=l.id
        JOIN questions q ON q.submission_id=s.id AND q.no=qt.question_no
        WHERE l.course_id=? AND q.verdict IN ('对','半对','错') AND s.report_published=1
    """, (course_id,)).fetchall()

    node_stats = {}
    for row in rows:
        tag = (row["tag"] or "").strip()
        if not tag:
            continue
        node_id = node_by_normalized.get(normalize_tag(tag)) or node_by_name.get(tag)
        if not node_id:
            continue
        stats = node_stats.setdefault(
            node_id, {"right": 0, "partial": 0, "wrong": 0, "lectures": set()})
        if row["verdict"] == "对":
            stats["right"] += 1
        elif row["verdict"] == "半对":
            stats["partial"] += 1
        elif row["verdict"] == "错":
            stats["wrong"] += 1
        stats["lectures"].add(row["lecture_title"])

    result_nodes = {}
    for node_id, stats in node_stats.items():
        total = stats["right"] + stats["partial"] + stats["wrong"]
        if not total:
            continue
        result_nodes[str(node_id)] = {
            "error_rate": round((stats["wrong"] + stats["partial"] * 0.5) / total, 3),
            "total_questions": total, "right": stats["right"],
            "partial": stats["partial"], "wrong": stats["wrong"],
            "lectures": sorted(stats["lectures"]),
        }
    return {"nodes": result_nodes, "course_name": course_name,
            "stats": {"covered_nodes": len(result_nodes), "total_nodes": total_nodes}}
