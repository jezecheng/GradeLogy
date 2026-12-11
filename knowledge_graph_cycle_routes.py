"""HTTP and async queue adapter for prerequisite-cycle analysis."""

import json
import logging

from flask import abort, flash, g, redirect, request, url_for

from utilities import knowledge_graph_cycle_runs

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, prerequisite_cycles,
             ai_endpoint, max_tokens, analyze_cycles, submit_task,
             finish_operation, pending_status, failed_status, clean_status,
             applied_status, discarded_status, rolled_back_status,
             validate_suggestions, apply_suggestions, restore_snapshot):
    def load_run(graph_id, run_id):
        row = get_db().execute(
            "SELECT * FROM kg_cycle_runs WHERE id=? AND graph_id=?",
            (run_id, graph_id)).fetchone()
        if not row:
            abort(404)
        return row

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

    @registry.route("/knowledge-graphs/<oid:gid>/cycles/<oid:rid>/apply", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_cycle_apply(gid, rid):
        kg_graph(gid, edit=True)
        db = get_db()
        run = load_run(gid, rid)
        if run["status"] != pending_status:
            flash("该成环分析结果已处理，不能重复应用")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        try:
            items = json.loads(run["suggestions"] or "[]")
        except (TypeError, ValueError):
            items = []
        if not isinstance(items, list):
            items = []
        selected = set()
        for part in (request.form.get("edge_ids") or "").split(","):
            try:
                selected.add(int(part))
            except (TypeError, ValueError):
                continue
        chosen = [item for item in items
                  if not selected or item.get("edge_id") in selected]
        suggestions = [{"action": item["action"], "edge_id": item["edge_id"],
                        "reason": item.get("reason") or ""} for item in chosen]
        if not suggestions:
            flash("没有可应用的成环修复建议")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        valid, rejected, _ = validate_suggestions(
            db, gid, suggestions, max_items=len(suggestions))
        if not valid:
            flash("这些修复建议未通过校验，请重新分析" +
                  (f"（{rejected[0]['reason']}）" if rejected else ""))
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        result = knowledge_graph_cycle_runs.apply_cycle_batch(
            db, gid, run, items, valid, rejected,
            apply_suggestions=apply_suggestions, pending_status=pending_status,
            applied_status=applied_status)
        remaining = result["remaining"]
        kg_log.info("应用知识图谱成环修复 user=%s#%s graph=%s run=%s 修复=%s 剩余=%s",
                    g.user["username"], g.user["id"], gid, rid,
                    len(valid), len(remaining))
        message = [f"已修复 {len(valid)} 处成环"]
        if rejected:
            message.append(f"{len(rejected)} 条未通过校验，已保留")
        message.append(f"剩余 {len(remaining)} 条待确认" if remaining
                       else "后续没有建图或编辑时可回滚")
        flash("；".join(message) + "。")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/cycles/<oid:rid>/discard", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_cycle_discard(gid, rid):
        kg_graph(gid, edit=True)
        db = get_db()
        run = load_run(gid, rid)
        if run["status"] not in (pending_status, failed_status, clean_status):
            flash("该成环分析结果已处理")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        db.execute("UPDATE kg_cycle_runs SET status=? WHERE id=?",
                   ((applied_status if run["snapshot"] else discarded_status), rid))
        db.commit()
        flash("已忽略这次成环建议" if not run["snapshot"]
              else "已忽略剩余成环建议；此前已应用的修复仍可回滚")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/cycles/<oid:rid>/rollback", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_cycle_rollback(gid, rid):
        kg_graph(gid, edit=True)
        result = knowledge_graph_cycle_runs.rollback_cycle_run(
            get_db(), gid, rid, load_run(gid, rid),
            restore_snapshot=restore_snapshot, applied_status=applied_status,
            rolled_back_status=rolled_back_status)
        if result["state"] == "no_snapshot":
            flash("这条成环分析结果没有可回滚的快照")
        elif result["state"] == "superseded":
            flash("之后已有新的成环修复被应用，请先回滚最新的那条")
        elif result["state"] == "rejected":
            flash(result["error"])
        else:
            flash("已回滚到成环修复应用前的图谱状态")
        return redirect(url_for("knowledge_graph_detail", gid=gid))
