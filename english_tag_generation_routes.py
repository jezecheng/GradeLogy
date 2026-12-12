"""Teacher routes for background English tagging and label-level deduplication."""
import logging
import sqlite3

from flask import flash, g, redirect, render_template, request, url_for

from utilities import english_tag_catalog, english_tag_generation

log = logging.getLogger("gradelogy.english_tag_generation")


def register(registry, deps):
    role_required = deps["role_required"]

    @registry.route("/system-bank/english-tags/bulk")
    @role_required("admin", "teacher")
    def english_tag_bulk_page():
        db = deps["get_db"]()
        catalog = english_tag_catalog.load_catalog()
        state = request.args.get("state", "pending_dedup")
        result = english_tag_generation.list_generated_labels(
            db, catalog_version=catalog["version"], status=state,
            query=request.args.get("q", ""),
            page=request.args.get("page", 1, type=int) or 1)
        return render_template("english_tag_bulk.html", catalog=catalog,
            stats=english_tag_generation.generation_stats(db,catalog["version"]),
            label_stats=english_tag_generation.generated_tag_stats(
                db,catalog["version"],viewer_id=g.user["id"],is_admin=g.user["role"]=="admin"),
            result=result)

    @registry.route("/system-bank/english-tags/bulk/generate", methods=["POST"])
    @role_required("admin", "teacher")
    def english_tag_bulk_generate():
        db = deps["get_db"]()
        catalog = english_tag_catalog.load_catalog()
        try:
            paper_id=request.form.get("paper_id",type=int)
            if paper_id is None:
                raise english_tag_generation.TagGenerationError("请先选择一张英语试卷")
            block = deps["offpeak"](g.user["id"])
            if block:
                raise english_tag_generation.TagGenerationError(block)
            api_url, api_key, model, config_error = deps["ai_endpoint"](g.user["id"])
            if config_error:
                raise english_tag_generation.TagGenerationError(config_error)
            batch_id, summary = english_tag_generation.create_generation_batch(
                db,catalog_version=catalog["version"],paper_id=paper_id,
                model=model,created_by=g.user["id"])
            db.commit()
        except (english_tag_generation.TagGenerationError,sqlite3.Error) as exc:
            db.rollback()
            flash(str(exc) or "英语批量标签任务未能创建。")
            return redirect(url_for("english_tag_bulk_page"))

        def runner(database, operation):
            try:
                result=english_tag_generation.run_generation_batch(
                    database,batch_id,endpoint=(api_url,api_key,model),
                    usage_hook=operation.get("usage_hook"),
                    progress=lambda message:deps["progress"](
                        operation,message,{"batch_id":batch_id}))
            except Exception as exc:  # persist terminal batch state even if worker fails
                database.rollback()
                log.exception("英语批量标签生成失败 batch=%s",batch_id)
                database.execute("UPDATE english_tag_generation_batches SET status='failed',"
                    "finished_at=CURRENT_TIMESTAMP,error=? WHERE id=?",(str(exc)[:1000],batch_id))
                database.commit()
                deps["finish_operation"](operation,"failed",str(exc))
                return
            operation_status="failed" if result["status"]=="partial" else "success"
            deps["finish_operation"](operation,operation_status,
                "部分母题失败，可重新提交剩余内容" if operation_status=="failed" else "",
                result=result)

        try:
            operation,error=deps["submit_task"](
                g.user["id"],"english_bulk_tag_generation",model=model,runner=runner,
                resource_key=f"english-tags:{catalog['version']}:paper:{summary['paper_id']}:batch:{batch_id}",
                dedup_key=f"english-bulk-tag-generation|{catalog['version']}")
        except Exception as exc:
            log.exception("英语批量标签任务入队失败 batch=%s",batch_id)
            operation,error=None,str(exc)
        if error or not operation:
            db.execute("UPDATE english_tag_generation_batches SET status='failed',"
                "finished_at=CURRENT_TIMESTAMP,error=? WHERE id=?",
                ((error or "任务入队失败")[:1000],batch_id))
            db.commit()
            flash(error or "批量标签任务入队失败。")
        else:
            flash(f"试卷「{summary['paper_title']}」标签生成已进入后台："
                  f"{summary['mother_count']} 个母题、"
                  f"{summary['total_parts']} 个小问；跳过听力 {summary['skipped_listening']}、"
                  f"作文 {summary['skipped_writing']}。可离开页面，任务不会逐题等待教师确认。")
        return redirect(url_for("english_tag_bulk_page"))

    @registry.route("/system-bank/english-tags/bulk/decision", methods=["POST"])
    @role_required("admin", "teacher")
    def english_tag_bulk_decision():
        db=deps["get_db"]()
        try:
            tag_id=request.form.get("tag_id",type=int)
            target_id=request.form.get("target_tag_id",type=int)
            if tag_id is None:
                raise english_tag_generation.TagGenerationError("生成标签编号无效")
            result=english_tag_generation.decide_generated_tag(
                db,tag_id=tag_id,reviewer_id=g.user["id"],
                action=request.form.get("decision",""),target_tag_id=target_id,
                note=request.form.get("note",""))
            db.commit()
        except (english_tag_generation.TagGenerationError,sqlite3.Error) as exc:
            db.rollback()
            flash(str(exc) or "标签查重操作失败。")
        else:
            messages={"distinct":"已标记为独立标签词条；没有改动任何题目。",
                      "merge":"已合并标签词条；题目级生成记录与 raw tags 均保留。",
                      "reject":"已将该生成标签标为不采用；原始题库未改动。"}
            flash(messages[result["action"]])
        return redirect(url_for("english_tag_bulk_page",state="pending_dedup"))
