"""Teacher HTTP adapters for course tag-to-graph bindings."""

import logging

from flask import flash, g, redirect, render_template, request, url_for

from utilities import course_tag_links as course_tag_service
from utilities import knowledge_graph_tags

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, own_course, get_links):
    @registry.route("/course/<oid:cid>/tag-links")
    @role_required("teacher", "admin")
    def course_tag_links(cid):
        course = own_course(cid)
        result = course_tag_service.binding_page_data(
            get_db(), course, get_links=get_links,
            match_node=knowledge_graph_tags.match_node)
        return render_template("course_tag_links.html", course=course,
                               graphs=result["graphs"], nodes_by_graph=result["nodes_by_graph"],
                               rows=result["rows"], unmatched=result["unmatched"])

    @registry.route("/course/<oid:cid>/tag-links/save", methods=["POST"])
    @role_required("teacher", "admin")
    def course_tag_links_save(cid):
        own_course(cid)
        result = course_tag_service.save_course_tag_links(
            get_db(), cid, request.form.getlist("tag"), request.form.getlist("node"),
            g.user["id"])
        kg_log.info("课程标签绑定 user=%s#%s course=%s saved=%s removed=%s skipped=%s",
                    g.user["username"], g.user["id"], cid,
                    result["saved"], result["removed"], result["skipped"])
        parts = []
        if result["saved"]:
            parts.append(f"已绑定 {result['saved']} 个")
        if result["removed"]:
            parts.append(f"已解除 {result['removed']} 个")
        flash("、".join(parts) + "知识点标签" if parts else "标签绑定未发生变化")
        return redirect(url_for("course_tag_links", cid=cid))
