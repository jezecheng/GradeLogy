"""HTTP and queue adapters for knowledge-graph structural audits."""

import json
import logging

from flask import abort, flash, g, redirect, url_for

from utilities import knowledge_graph_audit_runs

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, ai_endpoint,
             max_tokens, analyze_graph, submit_task, finish_operation,
             apply_audit, restore_snapshot, pending_status, applied_status,
             discarded_status, failed_status, rolled_back_status, clean_status):
    def load_audit(graph_id, audit_id):
        row = get_db().execute(
            "SELECT * FROM kg_audits WHERE id=? AND graph_id=?",
            (audit_id, graph_id)).fetchone()
        if not row:
            abort(404)
        return row

    @registry.route("/knowledge-graphs/<oid:gid>/audit", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_audit_run(gid):
        kg_graph(gid, edit=True)
        db = get_db()
        api_url, api_key, model, error = ai_endpoint(g.user["id"])
        if error:
            db.execute(
                "INSERT INTO kg_audits(graph_id,status,model,error,created_by) "
                "VALUES(?,?,?,?,?)", (gid, failed_status, "", error, g.user["id"]))
            db.commit()
            flash(f"图谱体检未执行：{error}")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        token_limit = max_tokens(g.user["id"], "max_tokens_kg_audit")
        created_by = g.user["id"]

        def runner(database, operation):
            try:
                suggestions, rejected, run_error = analyze_graph(
                    database, gid, api_url, api_key, model,
                    usage_hook=operation["usage_hook"], max_tokens=token_limit)
            except Exception as exc:  # noqa: BLE001 persist failure and finish operation
                run_error = str(exc)
                kg_log.exception("知识图谱体检失败 graph=%s", gid)
                suggestions, rejected = [], []
            if run_error:
                status = failed_status
            else:
                status = pending_status if suggestions else clean_status
            database.execute(
                "INSERT INTO kg_audits(graph_id,status,model,error,suggestions,rejected,"
                "operation_id,created_by) VALUES(?,?,?,?,?,?,?,?)",
                (gid, status, model, (run_error or "")[:500],
                 json.dumps(suggestions, ensure_ascii=False),
                 json.dumps(rejected, ensure_ascii=False), operation["id"], created_by))
            database.commit()
            kg_log.info("知识图谱体检 user=#%s graph=%s status=%s 建议=%s 拦截=%s",
                        created_by, gid, status, len(suggestions), len(rejected))
            finish_operation(operation, "failed" if run_error else "success", run_error)

        _operation, queue_error = submit_task(
            g.user["id"], "kg_audit", model=model, runner=runner,
            resource_key=f"knowledge_graph:{gid}", dedup_key=f"kg_audit|{gid}")
        flash(queue_error or "图谱体检已加入后台队列，可离开当前页面。")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/audit/<oid:aid>/apply", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_audit_apply(gid, aid):
        kg_graph(gid, edit=True)
        db = get_db()
        audit = load_audit(gid, aid)
        result = knowledge_graph_audit_runs.apply_audit_run(
            db, gid, audit, apply_suggestions=apply_audit,
            pending_status=pending_status, applied_status=applied_status)
        if result["state"] == "processed":
            flash("该体检结果已处理，不能重复应用")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        if result["state"] == "empty":
            flash("没有可应用的建议")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        kg_log.info("应用知识图谱体检 user=%s#%s graph=%s audit=%s 建议=%s",
                    g.user["username"], g.user["id"], gid, aid, result["count"])
        flash(f"已应用 {result['count']} 条体检建议；后续没有建图或编辑时可回滚。")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/audit/<oid:aid>/rollback", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_audit_rollback(gid, aid):
        kg_graph(gid, edit=True)
        result = knowledge_graph_audit_runs.rollback_audit_run(
            get_db(), gid, aid, load_audit(gid, aid),
            restore_snapshot=restore_snapshot, applied_status=applied_status,
            rolled_back_status=rolled_back_status)
        if result["state"] == "no_snapshot":
            flash("这条体检结果没有可回滚的快照")
        elif result["state"] == "superseded":
            flash("之后已有新的体检结果被应用，请先回滚最新的那条")
        elif result["state"] == "rejected":
            flash(result["error"])
        else:
            kg_log.info("回滚知识图谱体检 user=%s#%s graph=%s audit=%s",
                        g.user["username"], g.user["id"], gid, aid)
            flash("已回滚到体检应用前的图谱状态")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/audit/<oid:aid>/discard", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_audit_discard(gid, aid):
        kg_graph(gid, edit=True)
        db = get_db()
        audit = load_audit(gid, aid)
        if audit["status"] != pending_status:
            flash("该体检结果已处理")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        db.execute("UPDATE kg_audits SET status=? WHERE id=?",
                   (discarded_status, aid))
        db.commit()
        kg_log.info("忽略知识图谱体检 user=%s#%s graph=%s audit=%s",
                    g.user["username"], g.user["id"], gid, aid)
        flash("已忽略这次体检建议")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
