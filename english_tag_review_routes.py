"""Teacher UI and HTTP actions for AI-assisted English tag review."""
import sqlite3

from flask import flash, g, redirect, url_for

from utilities import english_tag_catalog, english_tag_review

def register(registry, deps):
    role_required = deps["role_required"]

    @registry.route("/system-bank/english-tags/review")
    @role_required("admin", "teacher")
    def english_tag_review_page():
        return redirect(url_for("english_tag_bulk_page"))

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
        return redirect(url_for("english_tag_bulk_page"))

    @registry.route("/system-bank/english-tags/sync", methods=["POST"])
    @role_required("admin", "teacher")
    def english_tag_assignments_sync():
        flash("逐题待审流程已停用；请改用按母题批量生成与标签词条查重。原始标签未改动。")
        return redirect(url_for("english_tag_bulk_page"))

    @registry.route("/system-bank/english-tags/suggest", methods=["POST"])
    @role_required("admin", "teacher")
    def english_tag_suggest_batch():
        flash("已停用逐题 AI 候选请求；请改用按母题后台批量生成。")
        return redirect(url_for("english_tag_bulk_page"))

    @registry.route("/system-bank/english-tags/decision", methods=["POST"])
    @role_required("admin", "teacher")
    def english_tag_review_decision():
        flash("已停用逐题确认；请在批量工作台按标签词条查重或合并。")
        return redirect(url_for("english_tag_bulk_page"))
