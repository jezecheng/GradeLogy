"""HTTP adapters for knowledge-graph collaborator permissions."""

import logging

from flask import abort, flash, g, redirect, request, url_for

from utilities import knowledge_graph_collaboration

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, role_labels):
    @registry.route("/knowledge-graphs/<oid:gid>/members", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_member_save(gid):
        graph = kg_graph(gid, manage=True)
        db = get_db()
        try:
            user_id = int(request.form.get("user_id") or 0)
        except (TypeError, ValueError):
            user_id = 0
        role = request.form.get("role") or "use"
        if role not in role_labels:
            role = "use"
        result = knowledge_graph_collaboration.upsert_member(
            db, gid, graph["created_by"], user_id, role)
        if result["state"] == "invalid_user":
            flash("请选择启用状态的老师账号")
        elif result["state"] == "owner":
            flash("创建者已拥有管理权限")
        else:
            user = result["user"]
            kg_log.info("设置知识图谱协作 user=%s#%s graph=%s member=%s role=%s",
                        g.user["username"], g.user["id"], gid, user_id, role)
            flash(f"已把「{user['display_name']}」设为{role_labels[role]}")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/members/<oid:uid>/remove", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_member_remove(gid, uid):
        kg_graph(gid, manage=True)
        knowledge_graph_collaboration.remove_member(get_db(), gid, uid)
        kg_log.info("移除知识图谱协作 user=%s#%s graph=%s member=%s",
                    g.user["username"], g.user["id"], gid, uid)
        flash("已移除该老师的协作权限")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
