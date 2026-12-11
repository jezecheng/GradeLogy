"""Read-only knowledge-graph JSON query endpoints."""

import json

from flask import abort, jsonify, render_template, request, url_for


def register(registry, role_required, *, get_db, kg_graph, graph_payload,
             concept_neighbors, relation_labels, kg_role, csrf_token,
             own_course, heatmap_data, normalize_tag):
    @registry.route("/knowledge-graphs/<oid:gid>/graph.json")
    @role_required("teacher", "admin")
    def knowledge_graph_graph_data(gid):
        """Return graph nodes/edges with stable concept links."""
        kg_graph(gid)
        payload = graph_payload(get_db(), gid)
        for node in payload["nodes"]:
            node["url"] = url_for("knowledge_graph_concept", gid=gid, nid=node["id"])
        return jsonify(payload)

    @registry.route("/knowledge-graphs/<oid:gid>/heatmap.json")
    @role_required("teacher", "admin")
    def knowledge_graph_heatmap_data(gid):
        kg_graph(gid)
        course_id = request.args.get("course_id", type=int)
        result = heatmap_data(
            get_db(), gid, course_id, require_course_access=own_course,
            normalize_tag=normalize_tag)
        return jsonify(result)

    @registry.route("/knowledge-graphs/<oid:gid>/neighbors.json")
    @role_required("teacher", "admin")
    def knowledge_graph_neighbors_data(gid):
        """Return one concept's neighbors with detail page links."""
        kg_graph(gid)
        node_id = request.args.get("node_id", type=int)
        if not node_id:
            abort(400)
        detail = concept_neighbors(get_db(), gid, node_id)
        if detail is None:
            abort(404)
        node = detail["node"]

        def with_url(items):
            return [dict(item, url=url_for("knowledge_graph_concept", gid=gid,
                                           nid=item["id"])) for item in items]

        return jsonify({
            "node": {
                "id": node["id"], "name": node["name"],
                "category": node["category"] or "未分类",
                "definition": node["definition"] or "",
                "confidence": node["confidence"] or 0,
                "url": url_for("knowledge_graph_concept", gid=gid, nid=node["id"]),
            },
            "prerequisites": with_url(detail["prerequisites"]),
            "dependents": with_url(detail["dependents"]),
            "others": with_url(detail["others"]),
        })

    @registry.route("/knowledge-graphs/<oid:gid>/scope.json")
    @role_required("teacher", "admin")
    def knowledge_graph_scope_data(gid):
        """Return nodes and internal edges for the currently selected graph scope."""
        graph = kg_graph(gid)
        db = get_db()
        ids = []
        for part in (request.args.get("ids") or "").split(","):
            part = part.strip()
            if part.isdigit() and int(part) not in ids:
                ids.append(int(part))
        ids = ids[:200]
        if not ids:
            return jsonify({"nodes": [], "edges": [], "can_edit": False,
                            "csrf": "", "node_total": 0, "edge_total": 0})
        placeholders = ",".join("?" * len(ids))
        rows = db.execute(
            f"SELECT * FROM kg_nodes WHERE graph_id=? AND id IN ({placeholders})",
            (gid, *ids)).fetchall()
        order = {node_id: index for index, node_id in enumerate(ids)}
        rows = sorted(rows, key=lambda row: order.get(row["id"], len(ids)))
        node_payload = []
        for row in rows:
            try:
                aliases = json.loads(row["aliases"] or "[]")
            except (TypeError, ValueError):
                aliases = []
            node_payload.append({
                "name": row["name"],
                "url": url_for("knowledge_graph_concept", gid=gid, nid=row["id"]),
                "category": row["category"] or "",
                "definition": row["definition"] or "",
                "aliases": "、".join(str(alias) for alias in aliases),
                "confidence": round((row["confidence"] or 0) * 100),
            })
        edge_rows = db.execute(
            f"SELECT e.*,s.name AS src_name,d.name AS dst_name FROM kg_edges e "
            f"JOIN kg_nodes s ON s.id=e.src_id JOIN kg_nodes d ON d.id=e.dst_id "
            f"WHERE e.graph_id=? AND e.src_id IN ({placeholders}) "
            f"AND e.dst_id IN ({placeholders}) ORDER BY e.confidence DESC,e.id LIMIT 400",
            (gid, *ids, *ids)).fetchall()
        edge_total = db.execute(
            f"SELECT COUNT(*) FROM kg_edges WHERE graph_id=? "
            f"AND src_id IN ({placeholders}) AND dst_id IN ({placeholders})",
            (gid, *ids, *ids)).fetchone()[0]
        can_edit = kg_role(graph) in ("manage", "edit")
        edge_payload = [{
            "relation": row["relation"],
            "relation_label": relation_labels.get(row["relation"], row["relation"]),
            "src_name": row["src_name"], "dst_name": row["dst_name"],
            "evidence": row["evidence"] or "",
            "confidence": round((row["confidence"] or 0) * 100),
            "reverse_url": (url_for("knowledge_graph_edge_reverse", gid=gid,
                                     eid=row["id"])
                            if row["relation"] == "prerequisite" else ""),
            "delete_url": url_for("knowledge_graph_edge_delete", gid=gid,
                                  eid=row["id"]),
        } for row in edge_rows]
        return jsonify({
            "nodes": node_payload, "edges": edge_payload, "can_edit": can_edit,
            "csrf": csrf_token(), "node_total": len(node_payload),
            "edge_total": edge_total,
        })

    @registry.route("/knowledge-graphs/<oid:gid>/concepts/<oid:nid>")
    @role_required("teacher", "admin")
    def knowledge_graph_concept(gid, nid):
        """Render one concept and its upstream/downstream neighborhood."""
        graph = kg_graph(gid)
        detail = concept_neighbors(get_db(), gid, nid)
        if not detail:
            abort(404)
        return render_template("knowledge_graph_concept.html", graph=graph,
                               detail=detail, relation_label=relation_labels)
