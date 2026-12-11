"""HTTP adapter for uploading graph materials and queueing construction."""

import logging
import os

from flask import abort, flash, g, jsonify, redirect, request, url_for

from utilities import knowledge_graph_material_ingest

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, upload_dir,
             max_upload_mb, allowed_extensions, now, pending_status,
             extract_material, start_build, failed_status,
             chunk_pending_status, chunk_running_status, chunk_failed_status,
             archive_root, material_file_path, delete_material, archive_material,
             restore_material_archive, bulk_archive_materials,
             material_view, status_counts, graph_counts, material_requests):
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

    @registry.route("/knowledge-graphs/materials/<oid:mid>/delete", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_material_delete(mid):
        db = get_db()
        material = db.execute("SELECT * FROM kg_materials WHERE id=?", (mid,)).fetchone()
        if not material:
            abort(404)
        kg_graph(material["graph_id"], edit=True)
        try:
            os.remove(material_file_path(
                material, archive_root=archive_root(), upload_root=upload_dir()))
        except OSError:
            pass
        delete_material(db, material)
        kg_log.info("删除知识图谱资料 user=%s#%s graph=%s material=%s file=%s",
                    g.user["username"], g.user["id"], material["graph_id"], mid,
                    material["filename"])
        flash(f"已删除资料「{material['filename']}」及其独有节点")
        return redirect(url_for("knowledge_graph_detail", gid=material["graph_id"]))

    @registry.route("/knowledge-graphs/materials/<oid:mid>/archive", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_material_archive(mid):
        db = get_db()
        material = db.execute("SELECT * FROM kg_materials WHERE id=?", (mid,)).fetchone()
        if not material:
            abort(404)
        kg_graph(material["graph_id"], edit=True)
        ok, error = archive_material(
            db, material, archive_root=archive_root(), upload_root=upload_dir())
        if ok:
            kg_log.info("归档知识图谱资料 user=%s#%s graph=%s material=%s",
                        g.user["username"], g.user["id"], material["graph_id"], mid)
            flash(f"已归档资料「{material['filename']}」，源文件已移出备份目录，可随时还原")
        else:
            flash(error)
        return redirect(url_for("knowledge_graph_detail", gid=material["graph_id"]))

    @registry.route("/knowledge-graphs/materials/<oid:mid>/restore", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_material_restore(mid):
        db = get_db()
        material = db.execute("SELECT * FROM kg_materials WHERE id=?", (mid,)).fetchone()
        if not material:
            abort(404)
        kg_graph(material["graph_id"], edit=True)
        ok, error = restore_material_archive(
            db, material, archive_root=archive_root(), upload_root=upload_dir())
        if ok:
            kg_log.info("还原知识图谱归档资料 user=%s#%s graph=%s material=%s",
                        g.user["username"], g.user["id"], material["graph_id"], mid)
            flash(f"已还原资料「{material['filename']}」的源文件")
        else:
            flash(error)
        return redirect(url_for("knowledge_graph_detail", gid=material["graph_id"]))

    def selected_material_ids():
        ids = request.form.getlist("material_ids")
        if not ids:
            ids = [part for part in str(request.form.get("material_ids", "")).split(",")
                   if part.strip()]
        return ids

    @registry.route("/knowledge-graphs/<oid:gid>/materials/bulk-archive", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_materials_bulk_archive(gid):
        kg_graph(gid, edit=True)
        success, failures = bulk_archive_materials(
            get_db(), gid, selected_material_ids(),
            archive_root=archive_root(), upload_root=upload_dir())
        if failures:
            flash("；".join(failures))
        if success:
            flash(f"已归档 {success} 份资料，源文件已移出备份目录，可随时还原")
        elif not failures:
            flash("未选择任何资料")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/materials/bulk-restore", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_materials_bulk_restore(gid):
        kg_graph(gid, edit=True)
        success, failures = bulk_archive_materials(
            get_db(), gid, selected_material_ids(), restore=True,
            archive_root=archive_root(), upload_root=upload_dir())
        if failures:
            flash("；".join(failures))
        if success:
            flash(f"已还原 {success} 份资料的源文件")
        elif not failures:
            flash("未选择任何资料")
        return redirect(url_for("knowledge_graph_detail", gid=gid))

    @registry.route("/knowledge-graphs/<oid:gid>/status.json")
    @role_required("teacher", "admin")
    def knowledge_graph_status(gid):
        kg_graph(gid)
        db = get_db()
        rows = db.execute(
            "SELECT * FROM kg_materials WHERE graph_id=? ORDER BY id DESC", (gid,)
        ).fetchall()
        materials = [material_view(db, row) for row in rows]
        payload = {
            "counts": graph_counts(db, gid),
            "status_counts": status_counts(materials),
            "building": any(item["style"] in ("pending", "building")
                             for item in materials),
            "materials": [{
                "id": item["id"], "label": item["label"], "style": item["style"],
                "icon": item["icon"], "error": item["error"] or "",
                "page_count": item["page_count"] or 0,
                "char_count": item["char_count"] or 0,
                "created_at_local": item["created_at_local"],
                "started_at_local": item["started_at_local"],
                "finished_at_local": item["finished_at_local"],
                "elapsed_text": item["elapsed_text"], "chunks": item["chunks"],
                "eta_s": item["eta_s"], "eta_text": item["eta_text"],
            } for item in materials],
        }
        material_id = request.args.get("material_id", type=int)
        if material_id is not None:
            if not any(item["id"] == material_id for item in materials):
                abort(404)
            payload["request_material_id"] = material_id
            payload["requests"] = material_requests(db, material_id)
        return jsonify(payload)
