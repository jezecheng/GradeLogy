"""Teacher UI and HTTP actions for AI-assisted English tag review."""
import logging
import sqlite3

from flask import abort, flash, g, redirect, render_template, request, url_for

from utilities import english_tag_catalog, english_tag_review

log = logging.getLogger("gradelogy.english_tag_review")


def register(registry, deps):
    role_required = deps["role_required"]

    @registry.route("/system-bank/english-tags/review")
    @role_required("admin", "teacher")
    def english_tag_review_page():
        db = deps["get_db"]()
        catalog = english_tag_catalog.load_catalog()
        result = english_tag_review.list_review_queue(
            db, state=request.args.get("state", "pending_review"),
            query=request.args.get("q", ""),
            page=request.args.get("page", 1, type=int) or 1,
            catalog_version=catalog["version"])
        return render_template(
            "english_tag_review.html", catalog=catalog, stats=english_tag_review.queue_stats(
                db, catalog_version=catalog["version"]), result=result)

    @registry.route("/system-bank/english-tags/publish-catalog", methods=["POST"])
    @role_required("admin", "teacher")
    def english_tag_catalog_publish():
        db = deps["get_db"]()
        try:
            result = english_tag_review.publish_approved_catalog(
                db, english_tag_catalog.load_catalog(), g.user["id"])
            db.commit()
        except (english_tag_review.TagReviewError, sqlite3.Error, ValueError) as exc:
            db.rollback()
            flash(str(exc) or "英语目录发布失败；没有写入映射。")
        else:
            flash(f"英语目录 {result['version']} 已发布：{result['entry_count']} 个目录项，"
                  f"{result['alias_count']} 个已审核别名；没有改写题库原始标签。")
        return redirect(url_for("english_tag_review_page"))

    @registry.route("/system-bank/english-tags/sync", methods=["POST"])
    @role_required("admin", "teacher")
    def english_tag_assignments_sync():
        db = deps["get_db"]()
        catalog = english_tag_catalog.load_catalog()
        try:
            result = english_tag_review.sync_english_assignments(db, catalog["version"])
            db.commit()
        except (english_tag_review.TagReviewError, sqlite3.Error) as exc:
            db.rollback()
            flash(str(exc) or "同步英语标签失败；原始标签未修改。")
        else:
            flash(f"已把 {result['inserted_count']} 条英语原始标签加入待审核队列；"
                  f"已有 {result['existing_count']} 条保持不变。原题库标签未改写。")
        return redirect(url_for("english_tag_review_page", state="pending_review"))

    @registry.route("/system-bank/english-tags/suggest", methods=["POST"])
    @role_required("admin", "teacher")
    def english_tag_suggest_batch():
        db = deps["get_db"]()
        catalog = english_tag_catalog.load_catalog()
        raw_ids = request.form.getlist("assignment_ids")
        try:
            assignment_ids = list(dict.fromkeys(int(value) for value in raw_ids if value.isdigit()))
            if not assignment_ids:
                assignment_ids = english_tag_review.next_unsuggested_assignment_ids(
                    db, catalog["version"], english_tag_review.MAX_AI_BATCH)
            if not assignment_ids:
                flash("当前没有可生成候选的英语待审核映射。")
                return redirect(url_for("english_tag_review_page"))
            if len(assignment_ids) > english_tag_review.MAX_AI_BATCH:
                raise english_tag_review.TagReviewError(
                    f"每批最多选择 {english_tag_review.MAX_AI_BATCH} 条标签映射。")
            block = deps["offpeak"](g.user["id"])
            if block:
                raise english_tag_review.TagReviewError(block)
            api_url, api_key, model, config_error = deps["ai_endpoint"](g.user["id"])
            if config_error:
                raise english_tag_review.TagReviewError(config_error)
        except (ValueError, english_tag_review.TagReviewError) as exc:
            flash(str(exc))
            return redirect(url_for("english_tag_review_page"))

        operation = deps["start_operation"](
            g.user["id"], "english_tag_mapping_suggestions", model,
            resource_key=f"english-tag-review:{catalog['version']}")
        try:
            result = english_tag_review.generate_candidate_suggestions(
                db, assignment_ids, catalog_version=catalog["version"],
                endpoint=(api_url, api_key, model), generated_by=g.user["id"],
                usage_hook=operation.get("usage_hook"))
            db.commit()
        except english_tag_review.TagReviewError as exc:
            db.rollback()
            deps["finish_operation"](operation, "failed", str(exc))
            flash(str(exc))
        except Exception as exc:
            db.rollback()
            log.exception("英语标签候选生成失败 user=%s", g.user["id"])
            deps["finish_operation"](operation, "failed", str(exc))
            flash("候选生成失败；没有修改原始题库标签，请稍后重试。")
        else:
            deps["finish_operation"](operation, "success",
                                      result={"assignment_count": result["assignment_count"],
                                              "suggestion_count": result["suggestion_count"]})
            flash(f"已为 {result['assignment_count']} 条小问生成 {result['suggestion_count']} 个候选；"
                  "候选尚未采用，原始标签没有改写。")
        return redirect(url_for("english_tag_review_page", state="pending_review"))

    @registry.route("/system-bank/english-tags/decision", methods=["POST"])
    @role_required("admin", "teacher")
    def english_tag_review_decision():
        db = deps["get_db"]()
        try:
            assignment_id = request.form.get("assignment_id", type=int)
            suggestion_id = request.form.get("suggestion_id", type=int)
            action = request.form.get("decision", "").strip()
            if assignment_id is None:
                raise english_tag_review.TagReviewError("映射编号无效")
            result = english_tag_review.record_teacher_decision(
                db, assignment_id=assignment_id, reviewer_id=g.user["id"],
                action=action, suggestion_id=suggestion_id,
                note=request.form.get("note", ""))
            db.commit()
        except (english_tag_review.TagReviewError, sqlite3.Error) as exc:
            db.rollback()
            flash(str(exc) or "审核操作失败；题库原始标签未更改。")
        else:
            messages = {
                "approve": "已确认该 canonical 映射；原始标签仍保留。",
                "reject": "已拒绝该 AI 候选；原始标签仍保留。",
                "unmapped": "已标记为当前无法映射；原始标签仍保留。",
                "propose_new": "已记录新概念提案；目录和原始标签均未更改。",
            }
            flash(messages[result["action"]])
        return redirect(url_for("english_tag_review_page", state="pending_review"))
