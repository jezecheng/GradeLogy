"""Scheduling, serial execution and startup recovery for graph material builds."""

import logging
import threading

kg_log = logging.getLogger("gradelogy.kg")


def start_build(graph_id, material_id, teacher_id, *, schedule_lock, enqueued,
                worker, application, thread_factory=None):
    """De-duplicate enqueue and launch one daemon worker for a material."""
    thread_factory = thread_factory or threading.Thread
    with schedule_lock:
        if material_id in enqueued:
            return False
        enqueued.add(material_id)
    try:
        thread_factory(
            target=worker, args=(graph_id, material_id, teacher_id),
            kwargs={"application": application()}, daemon=True).start()
    except Exception:
        with schedule_lock:
            enqueued.discard(material_id)
        raise
    return True


def run_build_worker(graph_id, material_id, teacher_id, *, execution_lock,
                     build_lock, schedule_lock, enqueued, service_app_context,
                     get_db, close_db, ai_endpoint, start_operation,
                     build_material, max_tokens, finish_operation,
                     pending_status, building_status, failed_status):
    """Run the material build, persist failures, serialize globally, and release slot."""
    try:
        # Serialize graph building with grading and other AI work, then with
        # all other graph workers in this application instance.
        with execution_lock:
            with build_lock:
                with service_app_context():
                    db = get_db()
                    try:
                        material = db.execute(
                            "SELECT status FROM kg_materials WHERE id=? AND graph_id=?",
                            (material_id, graph_id)).fetchone()
                        if not material or material["status"] not in (
                                pending_status, building_status):
                            return
                        api_url, api_key, model, error = ai_endpoint(teacher_id)
                        if error:
                            db.execute(
                                "UPDATE kg_materials SET status=?,error=?,"
                                "finished_at=CURRENT_TIMESTAMP WHERE id=?",
                                (failed_status, error, material_id))
                            db.commit()
                            return
                        operation = start_operation(
                            teacher_id, "kg_build", model, material_id=material_id,
                            resource_key=f"knowledge_graph:{graph_id}")
                        try:
                            result = build_material(
                                db, material_id, api_url, api_key, model,
                                usage_hook=operation["usage_hook"],
                                max_tokens=max_tokens(teacher_id, "max_tokens_kg_build"))
                        except Exception as exc:  # noqa: BLE001 persist worker failure
                            finish_operation(operation, "failed", str(exc))
                            db.execute(
                                "UPDATE kg_materials SET status=?,error=?,"
                                "finished_at=CURRENT_TIMESTAMP WHERE id=?",
                                (failed_status, str(exc)[:500], material_id))
                            db.commit()
                            kg_log.exception("知识图谱构建失败 material=%s", material_id)
                            return
                        if result:
                            finish_operation(operation, "success", "")
                        else:
                            row = db.execute(
                                "SELECT error FROM kg_materials WHERE id=?",
                                (material_id,)).fetchone()
                            finish_operation(operation, "failed", row["error"] if row else "")
                    finally:
                        close_db()
    finally:
        with schedule_lock:
            enqueued.discard(material_id)


def recover_active_materials(*, service_app_context, get_db, close_db,
                             pending_status, building_status, start_build):
    """Re-enqueue pending/running materials in stable upload order on startup."""
    with service_app_context():
        try:
            rows = get_db().execute(
                "SELECT id,graph_id,uploaded_by FROM kg_materials "
                "WHERE status IN (?,?) ORDER BY id",
                (pending_status, building_status)).fetchall()
        finally:
            close_db()
    for row in rows:
        start_build(row["graph_id"], row["id"], row["uploaded_by"])
    if rows:
        kg_log.info("已恢复 %s 份知识图谱资料的建图队列", len(rows))
    return len(rows)
