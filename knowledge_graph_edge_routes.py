"""HTTP adapters for knowledge-graph edge governance."""

import logging

from flask import abort, flash, g, redirect, url_for

from utilities import knowledge_graph_edges

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph,
             prerequisite_reachable, reverse_edge):
    @registry.route("/knowledge-graphs/<oid:gid>/edges/<oid:eid>/delete", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_edge_delete(gid, eid):
        kg_graph(gid, edit=True)
        edge = knowledge_graph_edges.delete_edge(get_db(), gid, eid)
        if not edge:
            abort(404)
        kg_log.info("删除知识图谱关系 user=%s#%s graph=%s edge=%s",
                    g.user["username"], g.user["id"], gid, eid)
        flash(f"已删除关系「{edge['src_name']} → {edge['dst_name']}」")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/edges/<oid:eid>/reverse", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_edge_reverse(gid, eid):
        kg_graph(gid, edit=True)
        result = knowledge_graph_edges.reverse_prerequisite(
            get_db(), gid, eid, prerequisite_reachable=prerequisite_reachable,
            reverse_edge=reverse_edge)
        if result["state"] == "missing":
            abort(404)
        edge = result["edge"]
        if result["state"] == "not_prerequisite":
            flash("只有前置关系可以反向")
        elif result["state"] == "cycle":
            flash("反向会与现有前置关系形成环，已取消")
        else:
            kg_log.info("反向知识图谱关系 user=%s#%s graph=%s edge=%s mirror=%s",
                        g.user["username"], g.user["id"], gid, eid, result["merged"])
            if result["merged"]:
                flash(f"反向边已存在，已合并去重为「{edge['dst_name']} → {edge['src_name']}」")
            else:
                flash(f"已反转为「{edge['dst_name']} → {edge['src_name']}」")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
