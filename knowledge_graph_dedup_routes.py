"""HTTP adapters and queue submission for graph deduplication runs."""

import json
import logging

from flask import abort, current_app, flash, g, redirect, request, url_for

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, service,
             ai_endpoint, max_tokens, submit_task, run_job,
             validate_suggestions, apply_suggestions, restore_snapshot):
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

    @registry.route("/knowledge-graphs/<oid:gid>/dedup/<oid:did>/check", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_dedup_check(gid, did):
        kg_graph(gid, edit=True)
        db = get_db()
        dedup = load_dedup(gid, did)
        if dedup["status"] != service.DEDUP_PENDING:
            flash("该去重结果已处理，无法检查")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        try:
            groups = json.loads(dedup["groups"] or "[]")
        except (TypeError, ValueError):
            groups = []
        if not isinstance(groups, list):
            groups = []
        selected = set()
        for part in (request.form.get("keep_ids") or "").split(","):
            try:
                selected.add(int(part))
            except (TypeError, ValueError):
                continue
        chosen = [item for item in groups if item.get("keep_id") in selected]
        if not chosen:
            flash("请先勾选要检查的合并簇")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        batch = service.DEDUP_APPLY_BATCH
        if len(chosen) > batch:
            flash(f"单次最多检查 {batch} 簇，请分批勾选（本次选中 {len(chosen)} 簇）")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        items = service.flatten_dedup_suggestions(chosen)
        valid, rejected, _ = validate_suggestions(db, gid, items)
        if rejected:
            reasons = "；".join(str(item.get("reason") or "") for item in rejected[:3])
            flash(f"检查完成：{len(valid)} 簇可应用，{len(rejected)} 簇未通过"
                  + (f"（{reasons}）" if reasons else ""))
        else:
            flash(f"检查通过：勾选的 {len(valid)} 簇均可应用")
        kg_log.info("检查知识图谱去重 user=%s#%s graph=%s dedup=%s 通过=%s 未通过=%s",
                    g.user["username"], g.user["id"], gid, did, len(valid), len(rejected))
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/dedup/<oid:did>/apply", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_dedup_apply(gid, did):
        kg_graph(gid, edit=True)
        db = get_db()
        dedup = load_dedup(gid, did)
        if dedup["status"] != service.DEDUP_PENDING:
            flash("该去重结果已处理，不能重复应用")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        try:
            groups = json.loads(dedup["groups"] or "[]")
        except (TypeError, ValueError):
            groups = []
        if not isinstance(groups, list):
            groups = []
        raw_ids = (request.form.get("keep_ids") or "").strip()
        selected = None
        if raw_ids:
            selected = set()
            for part in raw_ids.split(","):
                try:
                    selected.add(int(part))
                except (TypeError, ValueError):
                    continue
        batch = service.DEDUP_APPLY_BATCH
        if selected is None:
            chosen = groups[:batch]
        else:
            chosen = [item for item in groups if item.get("keep_id") in selected]
        if len(chosen) > batch:
            flash(f"单次最多应用 {batch} 簇，请分批提交（本次选中 {len(chosen)} 簇）")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        items = service.flatten_dedup_suggestions(chosen)
        if not items:
            flash("没有可应用的合并簇")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        valid, rejected, _ = validate_suggestions(db, gid, items)
        if not valid:
            flash("这些合并簇未通过校验，请重新去重" +
                  (f"（{rejected[0]['reason']}）" if rejected else ""))
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        applied = service.apply_dedup_batch(
            db, gid, dedup, groups, valid, rejected, apply_audit=apply_suggestions)
        remaining = applied["remaining"]
        kg_log.info("应用知识图谱去重 user=%s#%s graph=%s dedup=%s 簇=%s 剩余=%s",
                    g.user["username"], g.user["id"], gid, did, len(valid), len(remaining))
        message = [f"已应用 {len(valid)} 簇合并"]
        if rejected:
            message.append(f"{len(rejected)} 簇未通过校验，已保留待确认")
        message.append(f"剩余 {len(remaining)} 簇待确认，可继续分批应用" if remaining
                       else "后续没有建图或编辑时可回滚")
        flash("；".join(message) + "。")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/dedup/<oid:did>/rollback", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_dedup_rollback(gid, did):
        kg_graph(gid, edit=True)
        result = service.rollback_dedup_run(
            get_db(), gid, did, load_dedup(gid, did), restore_snapshot=restore_snapshot)
        if result["state"] == "no_snapshot":
            flash("这条去重结果没有可回滚的快照")
        elif result["state"] == "superseded":
            flash("之后已有新的去重结果被应用，请先回滚最新的那条")
        elif result["state"] == "rejected":
            flash(result["error"])
        else:
            kg_log.info("回滚知识图谱去重 user=%s#%s graph=%s dedup=%s",
                        g.user["username"], g.user["id"], gid, did)
            flash("已回滚到去重应用前的图谱状态")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/dedup/<oid:did>/discard", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_dedup_discard(gid, did):
        kg_graph(gid, edit=True)
        db = get_db()
        dedup = load_dedup(gid, did)
        if dedup["status"] not in (service.DEDUP_PENDING, service.DEDUP_FAILED,
                                   service.DEDUP_INTERRUPTED):
            flash("该去重结果已处理")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        db.execute("UPDATE kg_dedup_runs SET status=? WHERE id=?",
                   ((service.DEDUP_APPLIED if dedup["snapshot"]
                     else service.DEDUP_DISCARDED), did))
        db.commit()
        kg_log.info("忽略知识图谱去重 user=%s#%s graph=%s dedup=%s",
                    g.user["username"], g.user["id"], gid, did)
        flash("已忽略这次去重建议" if not dedup["snapshot"]
              else "已忽略剩余去重建议；此前已应用的合并仍可回滚")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
