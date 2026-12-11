"""HTTP and queue adapters for graph relevance analysis runs."""

import json
import logging

from flask import abort, current_app, flash, g, redirect, request, url_for

from utilities import knowledge_graph_relevance_runs

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, service,
             ai_endpoint, submit_task, finish_operation, validate_suggestions,
             apply_suggestions, restore_snapshot):
    def load_run(graph_id, run_id):
        row = get_db().execute(
            "SELECT * FROM kg_relevance_runs WHERE id=? AND graph_id=?",
            (run_id, graph_id)).fetchone()
        if not row:
            abort(404)
        return row

    def run_worker(database, operation, graph_id, run_id, api_url, api_key,
                   model, created_by, application):
        database.execute("UPDATE kg_relevance_runs SET operation_id=? WHERE id=?",
                         (operation["id"], run_id))
        database.commit()
        try:
            items, rejected, run_error, status = service.run_relevance_run(
                database, graph_id, run_id, api_url, api_key, model,
                usage_hook=operation["usage_hook"],
                task_context=application.app_context)
        except Exception as exc:  # noqa: BLE001 persist worker failure state
            run_error = str(exc)
            status = service.RELEVANCE_FAILED
            items, rejected = [], []
            kg_log.exception("知识图谱无关性分析失败 graph=%s run=%s", graph_id, run_id)
            try:
                database.execute(
                    "UPDATE kg_relevance_runs SET status=?,error=?,"
                    "finished_at=CURRENT_TIMESTAMP WHERE id=?",
                    (status, run_error[:500], run_id))
                database.commit()
            except Exception:
                database.rollback()
        kg_log.info("知识图谱无关性分析 user=#%s graph=%s run=%s status=%s 摘除=%s 拦截=%s",
                    created_by, graph_id, run_id, status, len(items), len(rejected))
        finish_operation(
            operation, "failed" if status == service.RELEVANCE_FAILED else "success",
            run_error)

    def submit_relevance_job(graph_id, run_id, api_url, api_key, model,
                             created_by, failure_status):
        application = current_app._get_current_object()
        db = get_db()

        def runner(database, operation):
            run_worker(database, operation, graph_id, run_id, api_url, api_key,
                       model, created_by, application)

        operation, queue_error = submit_task(
            created_by, "kg_relevance", model=model, runner=runner,
            resource_key=f"knowledge_graph:{graph_id}",
            dedup_key=f"kg_relevance|{graph_id}")
        if queue_error:
            db.execute(
                "UPDATE kg_relevance_runs SET status=?,error=?,"
                "finished_at=CURRENT_TIMESTAMP WHERE id=?",
                (failure_status, queue_error[:500], run_id))
            db.commit()
            return queue_error
        db.execute("UPDATE kg_relevance_runs SET operation_id=? WHERE id=?",
                   (operation["id"], run_id))
        db.commit()
        return ""

    @registry.route("/knowledge-graphs/<oid:gid>/relevance", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_relevance_run(gid):
        kg_graph(gid, edit=True)
        db = get_db()
        api_url, api_key, model, error = ai_endpoint(g.user["id"])
        if error:
            db.execute(
                "INSERT INTO kg_relevance_runs(graph_id,status,model,error,created_by,"
                "finished_at) VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)",
                (gid, service.RELEVANCE_FAILED, "", error, g.user["id"]))
            db.commit()
            flash(f"无关性分析未执行：{error}")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        run_id = service.create_relevance_run(
            db, gid, model=model, created_by=g.user["id"])
        queue_error = submit_relevance_job(
            gid, run_id, api_url, api_key, model, g.user["id"],
            service.RELEVANCE_FAILED)
        flash(queue_error or
              "无关性分析已加入后台队列，可离开当前页面；进度与断点会自动保留。")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/relevance/<oid:rid>/resume", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_relevance_resume(gid, rid):
        kg_graph(gid, edit=True)
        db = get_db()
        run = load_run(gid, rid)
        try:
            progress = json.loads(run["progress"] or "{}")
        except (TypeError, ValueError):
            progress = {}
        if not service.run_is_resumable(run["status"], progress):
            flash("该分析记录当前不可继续")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        api_url, api_key, model, error = ai_endpoint(g.user["id"])
        if error:
            flash(f"无关性分析未继续：{error}")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        db.execute("UPDATE kg_relevance_runs SET status=?,error='',finished_at=NULL WHERE id=?",
                   (service.RELEVANCE_RUNNING, rid))
        db.commit()
        queue_error = submit_relevance_job(
            gid, rid, api_url, api_key, model, g.user["id"], run["status"])
        flash(queue_error or "已从断点继续分析，已完成的批次不会重复判定。")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/relevance/<oid:rid>/apply", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_relevance_apply(gid, rid):
        kg_graph(gid, edit=True)
        db = get_db()
        run = load_run(gid, rid)
        if run["status"] != service.RELEVANCE_PENDING:
            flash("该分析结果已处理，不能重复应用")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        try:
            items = json.loads(run["suggestions"] or "[]")
        except (TypeError, ValueError):
            items = []
        if not isinstance(items, list):
            items = []
        selected = set()
        for part in (request.form.get("node_ids") or "").split(","):
            try:
                selected.add(int(part))
            except (TypeError, ValueError):
                continue
        chosen = [item for item in items
                  if not selected or item.get("node_id") in selected]
        suggestions = [{"action": "prune_node", "node_id": item["node_id"],
                        "reason": item.get("reason") or ""} for item in chosen]
        if not suggestions:
            flash("没有可应用的摘除建议")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        valid, rejected, _ = validate_suggestions(
            db, gid, suggestions, max_items=len(suggestions))
        if not valid:
            flash("这些摘除建议未通过校验，请重新分析" +
                  (f"（{rejected[0]['reason']}）" if rejected else ""))
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        applied = knowledge_graph_relevance_runs.apply_relevance_batch(
            db, gid, run, items, valid, rejected,
            apply_suggestions=apply_suggestions,
            pending_status=service.RELEVANCE_PENDING,
            applied_status=service.RELEVANCE_APPLIED)
        remaining = applied["remaining"]
        kg_log.info("应用知识图谱无关性分析 user=%s#%s graph=%s run=%s 摘除=%s 剩余=%s",
                    g.user["username"], g.user["id"], gid, rid, len(valid), len(remaining))
        message = [f"已摘除 {len(valid)} 个无关概念及其关系"]
        if rejected:
            message.append(f"{len(rejected)} 条未通过校验，已保留")
        message.append(f"剩余 {len(remaining)} 条待确认" if remaining
                       else "后续没有建图或编辑时可回滚")
        flash("；".join(message) + "。")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/relevance/<oid:rid>/discard", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_relevance_discard(gid, rid):
        kg_graph(gid, edit=True)
        db = get_db()
        run = load_run(gid, rid)
        if run["status"] not in (service.RELEVANCE_PENDING, service.RELEVANCE_FAILED,
                                 service.RELEVANCE_INTERRUPTED):
            flash("该分析结果已处理")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        db.execute("UPDATE kg_relevance_runs SET status=? WHERE id=?",
                   ((service.RELEVANCE_APPLIED if run["snapshot"]
                     else service.RELEVANCE_DISCARDED), rid))
        db.commit()
        flash("已忽略这次分析建议" if not run["snapshot"]
              else "已忽略剩余分析建议；此前已应用的摘除仍可回滚")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/relevance/<oid:rid>/rollback", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_relevance_rollback(gid, rid):
        kg_graph(gid, edit=True)
        result = knowledge_graph_relevance_runs.rollback_relevance_run(
            get_db(), gid, rid, load_run(gid, rid),
            restore_snapshot=restore_snapshot,
            applied_status=service.RELEVANCE_APPLIED,
            rolled_back_status=service.RELEVANCE_ROLLED_BACK)
        if result["state"] == "no_snapshot":
            flash("这条分析结果没有可回滚的快照")
        elif result["state"] == "superseded":
            flash("之后已有新的分析结果被应用，请先回滚最新的那条")
        elif result["state"] == "rejected":
            flash(result["error"])
        else:
            flash("已回滚到无关性分析应用前的图谱状态")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
