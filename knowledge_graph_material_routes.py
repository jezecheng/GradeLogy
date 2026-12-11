"""HTTP adapter for uploading graph materials and queueing construction."""

import logging

from flask import flash, g, redirect, request, url_for

from utilities import knowledge_graph_material_ingest

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, upload_dir,
             max_upload_mb, allowed_extensions, now, pending_status,
             extract_material, start_build):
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
