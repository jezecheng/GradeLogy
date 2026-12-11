"""HTTP and async queue adapter for prerequisite-cycle analysis."""

import json
import logging

from flask import flash, g, redirect, url_for

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, prerequisite_cycles,
             ai_endpoint, max_tokens, analyze_cycles, submit_task,
             finish_operation, pending_status, failed_status, clean_status):
    @registry.route("/knowledge-graphs/<oid:gid>/cycles/analyze", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_cycle_run(gid):
        kg_graph(gid, edit=True)
        db = get_db()
        if not prerequisite_cycles(db, gid):
            flash("当前没有前置关系成环，无需分析")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        api_url, api_key, model, error = ai_endpoint(g.user["id"])
        if error:
            db.execute(
                "INSERT INTO kg_cycle_runs(graph_id,status,model,error,created_by) "
                "VALUES(?,?,?,?,?)",
                (gid, failed_status, "", error, g.user["id"]))
            db.commit()
            flash(f"成环分析未执行：{error}")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        token_limit = max_tokens(g.user["id"], "max_tokens_kg_audit")
        created_by = g.user["id"]

        def runner(database, operation):
            try:
                suggestions, rejected, run_error = analyze_cycles(
                    database, gid, api_url, api_key, model,
                    usage_hook=operation["usage_hook"], max_tokens=token_limit)
            except Exception as exc:  # noqa: BLE001 worker must persist a terminal result
                run_error = str(exc)
                kg_log.exception("知识图谱成环分析失败 graph=%s", gid)
                suggestions, rejected = [], []
            status = (failed_status if run_error else
                      pending_status if suggestions else clean_status)
            database.execute(
                "INSERT INTO kg_cycle_runs(graph_id,status,model,error,suggestions,rejected,"
                "operation_id,created_by) VALUES(?,?,?,?,?,?,?,?)",
                (gid, status, model, (run_error or "")[:500],
                 json.dumps(suggestions, ensure_ascii=False),
                 json.dumps(rejected, ensure_ascii=False), operation["id"], created_by))
            database.commit()
            kg_log.info("知识图谱成环分析 user=#%s graph=%s status=%s 建议=%s 拦截=%s",
                        created_by, gid, status, len(suggestions), len(rejected))
            finish_operation(operation, "failed" if run_error else "success", run_error)

        _operation, queue_error = submit_task(
            g.user["id"], "kg_cycle", model=model, runner=runner,
            resource_key=f"knowledge_graph:{gid}", dedup_key=f"kg_cycle|{gid}")
        flash(queue_error or "成环分析已加入后台队列，可离开当前页面。")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
