"""HTTP and async queue adapter for graph category-map analysis."""

import json
import logging

from flask import flash, g, redirect, url_for

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, ai_endpoint,
             max_tokens, analyze_categories, submit_task, finish_operation,
             failed_status, pending_status, clean_status):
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
