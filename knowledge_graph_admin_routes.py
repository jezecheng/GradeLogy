"""HTTP adapters for knowledge-graph metadata and lifecycle operations."""

import logging

from flask import flash, g, redirect, request, url_for

from utilities import knowledge_graph_admin

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, upload_dir,
             temporary_global_access):
    @registry.route("/knowledge-graphs/<oid:gid>/edit", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_edit(gid):
        """Update graph name/description without changing its scope."""
        if temporary_global_access():
            kg_graph(gid, edit=True)
        else:
            kg_graph(gid, manage=True)
        name = request.form.get("name", "").strip()[:80]
        if not name:
            flash("图谱名称不能为空")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        description = request.form.get("description", "").strip()[:300]
        knowledge_graph_admin.update_metadata(get_db(), gid, name, description)
        kg_log.info("编辑知识图谱 user=%s#%s id=%s name=%s",
                    g.user["username"], g.user["id"], gid, name)
        flash("已更新图谱信息")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/delete", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_delete(gid):
        graph = kg_graph(gid, manage=True)
        knowledge_graph_admin.delete_graph(get_db(), gid, upload_dir())
        kg_log.info("删除知识图谱 user=%s#%s id=%s name=%s",
                    g.user["username"], g.user["id"], gid, graph["name"])
        flash(f"已删除知识图谱「{graph['name']}」")
        return redirect(url_for("knowledge_graphs"))
