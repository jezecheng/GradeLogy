"""HTTP adapter for uploading graph materials and queueing construction."""

import logging

from flask import abort, flash, g, redirect, request, url_for

from utilities import knowledge_graph_material_ingest

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, upload_dir,
             max_upload_mb, allowed_extensions, now, pending_status,
             extract_material, start_build, failed_status,
             chunk_pending_status, chunk_running_status, chunk_failed_status):
    @registry.route("/knowledge-graphs/<oid:gid>/materials", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_upload(gid):
        kg_graph(gid, edit=True)
        files = [item for item in request.files.getlist("files")
                 if item and item.filename]
        if not files:
            flash("请选择要上传的资料文件")
            return redirect(url_for("knowledge_graph_detail", gid=gid))

        db = get_db()
        queued = 0
        for upload in files:
            result = knowledge_graph_material_ingest.ingest_material(
                db, gid, upload, upload_root=upload_dir(),
                max_upload_mb=max_upload_mb(),
                allowed_extensions=allowed_extensions, uploaded_by=g.user["id"],
                now=now, pending_status=pending_status,
                extract_material=extract_material, start_build=start_build)
            flash(result["message"])
            if result["state"] == "queued":
                queued += 1
                kg_log.info(
                    "上传知识图谱资料 user=%s#%s graph=%s material=%s file=%s size=%s chunks=%s",
                    g.user["username"], g.user["id"], gid, result["material_id"],
                    upload.filename, result["size"], result["chunks"])
        if queued > 1:
            flash(f"共 {queued} 份资料已排队，将逐个建图，可在下方查看每份状态")
        if queued:
            db.execute("UPDATE knowledge_graphs SET updated_at=CURRENT_TIMESTAMP WHERE id=?",
                       (gid,))
            db.commit()
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/materials/<oid:mid>/retry", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_material_retry(mid):
        db = get_db()
        result = knowledge_graph_material_ingest.retry_material(
            db, mid, failed_status=failed_status, pending_status=pending_status,
            chunk_pending_status=chunk_pending_status,
            chunk_running_status=chunk_running_status,
            chunk_failed_status=chunk_failed_status,
            authorize_graph=lambda gid: kg_graph(gid, edit=True))
        if result["state"] == "missing":
            abort(404)
        material = result["material"]
        if result["state"] == "not_failed":
            flash("只有处理失败的资料可以重试")
            return redirect(url_for("knowledge_graph_detail", gid=material["graph_id"]))
        queued = start_build(material["graph_id"], mid, g.user["id"])
        kg_log.info("重试知识图谱资料建图 user=%s#%s graph=%s material=%s queued=%s",
                    g.user["username"], g.user["id"], material["graph_id"], mid, queued)
        flash("已加入重试队列，将复用已成功的文本块" if queued
              else "该资料已在建图队列中")
        return redirect(url_for("knowledge_graph_detail", gid=material["graph_id"]))
