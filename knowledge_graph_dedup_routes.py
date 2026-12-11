"""HTTP adapters and queue submission for graph deduplication runs."""

import json
import logging

from flask import abort, current_app, flash, g, redirect, url_for

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, service,
             ai_endpoint, max_tokens, submit_task, run_job):
    def submit_dedup_job(graph_id, run_id, api_url, api_key, model,
                         token_limit, created_by, failure_status):
        """Enqueue one resumable run and persist queue/operation state."""
        application = current_app._get_current_object()
        db = get_db()

        def runner(database, operation):
            database.execute("UPDATE kg_dedup_runs SET operation_id=? WHERE id=?",
                             (operation["id"], run_id))
            database.commit()
            run_job(database, operation, graph_id, run_id, api_url, api_key,
                    model, token_limit, created_by, application)

        operation, queue_error = submit_task(
            created_by, "kg_dedup", model=model, runner=runner,
            resource_key=f"knowledge_graph:{graph_id}",
            dedup_key=f"kg_dedup|{graph_id}")
        if queue_error:
            db.execute(
                "UPDATE kg_dedup_runs SET status=?,error=?,"
                "finished_at=CURRENT_TIMESTAMP WHERE id=?",
                (failure_status, queue_error[:500], run_id))
            db.commit()
            return queue_error
        db.execute("UPDATE kg_dedup_runs SET operation_id=? WHERE id=?",
                   (operation["id"], run_id))
        db.commit()
        return ""

    def load_dedup(graph_id, run_id):
        row = get_db().execute(
            "SELECT * FROM kg_dedup_runs WHERE id=? AND graph_id=?",
            (run_id, graph_id)).fetchone()
        if not row:
            abort(404)
        return row

    @registry.route("/knowledge-graphs/<oid:gid>/dedup", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_dedup_run(gid):
        kg_graph(gid, edit=True)
        db = get_db()
        api_url, api_key, model, error = ai_endpoint(g.user["id"])
        if error:
            db.execute(
                "INSERT INTO kg_dedup_runs(graph_id,status,model,error,created_by,finished_at) "
                "VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)",
                (gid, service.DEDUP_FAILED, "", error, g.user["id"]))
            db.commit()
            flash(f"智能去重未执行：{error}")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        token_limit = max_tokens(g.user["id"], "max_tokens_kg_dedup")
        run_id = service.create_dedup_run(
            db, gid, model=model, created_by=g.user["id"])
        queue_error = submit_dedup_job(
            gid, run_id, api_url, api_key, model, token_limit, g.user["id"],
            service.DEDUP_FAILED)
        flash(queue_error or
              "智能去重已加入后台队列，可离开当前页面；进度与断点会自动保留。")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/dedup/<oid:did>/resume", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_dedup_resume(gid, did):
        kg_graph(gid, edit=True)
        db = get_db()
        dedup = load_dedup(gid, did)
        try:
            progress = json.loads(dedup["progress"] or "{}")
        except (TypeError, ValueError):
            progress = {}
        if not service.run_is_resumable(dedup["status"], progress):
            flash("该去重记录当前不可继续")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        api_url, api_key, model, error = ai_endpoint(g.user["id"])
        if error:
            flash(f"智能去重未继续：{error}")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        token_limit = max_tokens(g.user["id"], "max_tokens_kg_dedup")
        db.execute("UPDATE kg_dedup_runs SET status=?,error='',finished_at=NULL WHERE id=?",
                   (service.DEDUP_RUNNING, did))
        db.commit()
        queue_error = submit_dedup_job(
            gid, did, api_url, api_key, model, token_limit, g.user["id"],
            dedup["status"])
        if queue_error:
            flash(queue_error)
        else:
            kg_log.info("续跑知识图谱去重 user=%s#%s graph=%s dedup=%s",
                        g.user["username"], g.user["id"], gid, did)
            flash("已从断点继续去重，已完成的候选组不会重复判定。")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
