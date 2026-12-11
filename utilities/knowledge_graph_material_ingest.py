"""Material validation, duplicate detection, text extraction and build enqueue."""

import hashlib
import os
import secrets


def ingest_material(db, graph_id, upload, *, upload_root, max_upload_mb,
                    allowed_extensions, uploaded_by, now, pending_status,
                    extract_material, start_build):
    filename = upload.filename
    ext = os.path.splitext(filename)[1].lower()
    if ext not in allowed_extensions:
        return {"state": "unsupported",
                "message": f"「{filename}」格式不支持，只接受 PDF / Word / Markdown / TXT"}

    stored = f"{now():%Y%m%d%H%M%S}_{secrets.token_hex(4)}{ext}"
    abs_dir = os.path.join(upload_root, "kg", str(graph_id))
    os.makedirs(abs_dir, exist_ok=True)
    abs_path = os.path.join(abs_dir, stored)
    digest = hashlib.sha256()
    size = 0
    too_big = False
    with open(abs_path, "wb") as target:
        while True:
            chunk = upload.stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > max_upload_mb * 1024 * 1024:
                too_big = True
                break
            digest.update(chunk)
            target.write(chunk)
    if too_big:
        os.remove(abs_path)
        return {"state": "too_large", "size": size,
                "message": f"「{filename}」超过 {max_upload_mb}MB，已跳过"}

    sha = digest.hexdigest()
    duplicate = db.execute(
        "SELECT id FROM kg_materials WHERE graph_id=? AND sha256=?",
        (graph_id, sha)).fetchone()
    if duplicate:
        os.remove(abs_path)
        return {"state": "duplicate",
                "message": f"「{filename}」与已上传资料内容相同，未重复导入"}

    cursor = db.execute(
        "INSERT INTO kg_materials(graph_id,filename,stored_name,mime,size,sha256,status,uploaded_by) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (graph_id, filename[:200], f"kg/{graph_id}/{stored}", upload.mimetype or "",
         size, sha, pending_status, uploaded_by))
    db.commit()
    material = db.execute("SELECT * FROM kg_materials WHERE id=?",
                          (cursor.lastrowid,)).fetchone()
    chunks, _truncated = extract_material(db, material, abs_path)
    if not chunks:
        failed = db.execute("SELECT error FROM kg_materials WHERE id=?",
                            (material["id"],)).fetchone()
        return {"state": "parse_failed", "material_id": material["id"],
                "message": f"「{filename}」解析失败：{failed['error'] if failed else '未知原因'}"}

    start_build(graph_id, material["id"], uploaded_by)
    return {"state": "queued", "material_id": material["id"],
            "size": size, "chunks": chunks,
            "message": f"「{filename}」已解析 {chunks} 个文本块，已加入建图队列"}


def retry_material(db, material_id, *, failed_status, pending_status,
                   chunk_pending_status, chunk_running_status, chunk_failed_status,
                   authorize_graph):
    """Reset a failed material and unfinished chunks without touching successes."""
    material = db.execute("SELECT * FROM kg_materials WHERE id=?", (material_id,)).fetchone()
    if not material:
        return {"state": "missing"}
    authorize_graph(material["graph_id"])
    if material["status"] != failed_status:
        return {"state": "not_failed", "material": material}
    db.execute("UPDATE kg_materials SET status=?,error='',finished_at=NULL WHERE id=?",
               (pending_status, material_id))
    db.execute("UPDATE kg_chunks SET status=?,error='',started_at=NULL,finished_at=NULL "
               "WHERE material_id=? AND status IN (?,?)",
               (chunk_pending_status, material_id, chunk_running_status, chunk_failed_status))
    db.commit()
    return {"state": "reset", "material": material}
