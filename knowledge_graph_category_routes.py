"""HTTP and async queue adapter for graph category-map analysis."""

import json
import logging

from flask import abort, flash, g, redirect, request, url_for

from utilities import knowledge_graph_category_runs

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, ai_endpoint,
             max_tokens, analyze_categories, submit_task, finish_operation,
             failed_status, pending_status, clean_status, applied_status,
             discarded_status, rolled_back_status, apply_mappings,
             restore_snapshot):
    def load_map(graph_id, map_id):
        row = get_db().execute(
            "SELECT * FROM kg_category_maps WHERE id=? AND graph_id=?",
            (map_id, graph_id)).fetchone()
        if not row:
            abort(404)
        return row

    @registry.route("/knowledge-graphs/<oid:gid>/categories/analyze", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_category_run(gid):
        kg_graph(gid, edit=True)
        db = get_db()
        api_url, api_key, model, error = ai_endpoint(g.user["id"])
        if error:
            db.execute(
                "INSERT INTO kg_category_maps(graph_id,status,model,error,created_by) "
                "VALUES(?,?,?,?,?)",
                (gid, failed_status, "", error, g.user["id"]))
            db.commit()
            flash(f"分类重构未执行：{error}")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        token_limit = max_tokens(g.user["id"], "max_tokens_kg_category")
        created_by = g.user["id"]

        def runner(database, operation):
            try:
                mappings, rejected, run_error = analyze_categories(
                    database, gid, api_url, api_key, model,
                    usage_hook=operation["usage_hook"], max_tokens=token_limit)
            except Exception as exc:  # noqa: BLE001 persist async error state
                run_error = str(exc)
                kg_log.exception("知识图谱分类重构失败 graph=%s", gid)
                mappings, rejected = [], []
            if run_error:
                status = failed_status
            elif mappings:
                status = pending_status
            else:
                status = clean_status
            database.execute(
                "INSERT INTO kg_category_maps(graph_id,status,model,error,mappings,rejected,"
                "operation_id,created_by) VALUES(?,?,?,?,?,?,?,?)",
                (gid, status, model, (run_error or "")[:500],
                 json.dumps(mappings, ensure_ascii=False),
                 json.dumps(rejected, ensure_ascii=False), operation["id"], created_by))
            database.commit()
            kg_log.info("知识图谱分类重构 user=#%s graph=%s status=%s 映射=%s 拦截=%s",
                        created_by, gid, status, len(mappings), len(rejected))
            finish_operation(operation, "failed" if run_error else "success", run_error)

        _operation, queue_error = submit_task(
            g.user["id"], "kg_category", model=model, runner=runner,
            resource_key=f"knowledge_graph:{gid}")
        flash(queue_error or "分类重构已加入后台队列，可离开当前页面。")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/categories/<oid:mid>/apply", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_category_apply(gid, mid):
        kg_graph(gid, edit=True)
        db = get_db()
        record = load_map(gid, mid)
        if record["status"] != pending_status:
            flash("该分类重构结果已处理，不能重复应用")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        try:
            items = json.loads(record["mappings"] or "[]")
        except (TypeError, ValueError):
            items = []
        if not items:
            flash("没有可应用的分类映射")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        picked = []
        for raw in request.form.getlist("selected"):
            try:
                index = int(raw)
            except (TypeError, ValueError):
                continue
            if 0 <= index < len(items) and index not in picked:
                picked.append(index)
        if not picked:
            flash("请先勾选要应用的映射")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        chosen = [items[index] for index in picked]
        skipped = [{"text": items[index].get("label") or items[index].get("from") or "",
                    "reason": "本次未勾选，未应用"}
                   for index in range(len(items)) if index not in picked]
        result = knowledge_graph_category_runs.apply_category_map(
            db, gid, record, chosen, skipped, apply_mappings=apply_mappings,
            applied_status=applied_status)
        kg_log.info("应用知识图谱分类重构 user=%s#%s graph=%s map=%s 选中=%s 跳过=%s",
                    g.user["username"], g.user["id"], gid, mid,
                    result["applied_count"], result["skipped_count"])
        flash(f"已应用选中的 {result['applied_count']} 条分类映射"
              + (f"，{result['skipped_count']} 条未勾选保留原分类"
                 if result["skipped_count"] else "")
              + "，可随时回滚")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/categories/<oid:mid>/rollback", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_category_rollback(gid, mid):
        kg_graph(gid, edit=True)
        result = knowledge_graph_category_runs.rollback_category_map(
            get_db(), gid, mid, load_map(gid, mid),
            restore_snapshot=restore_snapshot, applied_status=applied_status,
            rolled_back_status=rolled_back_status)
        if result["state"] == "no_snapshot":
            flash("这条分类重构没有可回滚的快照")
        elif result["state"] == "superseded":
            flash("之后已有新的分类重构被应用，请先回滚最新的那条")
        elif result["state"] == "rejected":
            flash(result["error"])
        else:
            kg_log.info("回滚知识图谱分类重构 user=%s#%s graph=%s map=%s",
                        g.user["username"], g.user["id"], gid, mid)
            flash("已回滚到分类重构前的图谱状态")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/categories/<oid:mid>/discard", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_category_discard(gid, mid):
        kg_graph(gid, edit=True)
        db = get_db()
        record = load_map(gid, mid)
        if record["status"] != pending_status:
            flash("该分类重构结果已处理")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        db.execute("UPDATE kg_category_maps SET status=? WHERE id=?",
                   (discarded_status, mid))
        db.commit()
        kg_log.info("忽略知识图谱分类重构 user=%s#%s graph=%s map=%s",
                    g.user["username"], g.user["id"], gid, mid)
        flash("已忽略这次分类重构建议")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
