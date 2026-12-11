"""Cross-source state changes for a student's unified wrong-question notebook."""

VALID_STATUSES = ("open", "reviewed", "mastered")


def _write_status(db, student_id, item, status, sync_manual_status):
    source, record_id = item["source_type"], item["id"]
    if source == "homework":
        db.execute(
            "INSERT INTO student_question_reviews(student_id,question_id,status,mastered_at,updated_at) "
            "VALUES(?,?,?,CASE WHEN ?='mastered' THEN CURRENT_TIMESTAMP ELSE NULL END,CURRENT_TIMESTAMP) "
            "ON CONFLICT(student_id,question_id) DO UPDATE SET status=excluded.status,"
            "mastered_at=excluded.mastered_at,updated_at=CURRENT_TIMESTAMP",
            (student_id, record_id, status, status))
    elif source == "bank":
        db.execute("UPDATE student_bank_question_reviews SET status=?,revision=revision+1,"
                   "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                   (status, record_id, student_id))
    elif source == "school":
        db.execute("UPDATE student_exam_question_reviews SET status=?,revision=revision+1,"
                   "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                   (status, record_id, student_id))
    else:
        db.execute("UPDATE student_manual_wrong_questions SET status=?,"
                   "mastered_at=CASE WHEN ?='mastered' THEN CURRENT_TIMESTAMP ELSE NULL END,"
                   "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                   (status, status, record_id, student_id))
        sync_manual_status(db, student_id, record_id)


def set_status(db, student_id, item, status, *, item_exists, question_id,
               get_note, sync_manual_status):
    """Update one visible notebook item in an immediate transaction."""
    db.execute("BEGIN IMMEDIATE")
    if not item_exists(db, student_id, item):
        db.rollback()
        return 404, {"error": "找不到该题目或无权访问"}
    source, record_id = item["source_type"], item["id"]
    if status in ("reviewed", "mastered"):
        qid = question_id(db, student_id, item)
        if not get_note(db, student_id, source, qid):
            db.rollback()
            return 400, {"error": "请先补录当时的答案，再标记学习状态",
                         "need_answer": True, "source_type": source,
                         "record_id": record_id, "qid": qid}
    _write_status(db, student_id, item, status, sync_manual_status)
    db.commit()
    label = {"open": "未掌握", "reviewed": "学习中", "mastered": "熟练掌握"}[status]
    return 200, {"status": status, "message": f"已标记为{label}"}


def set_batch_status(db, student_id, items, status, *, item_exists, question_id,
                     get_note, sync_manual_status):
    """Update multiple visible notebook items atomically or leave all unchanged."""
    db.execute("BEGIN IMMEDIATE")
    if any(not item_exists(db, student_id, item) for item in items):
        db.rollback()
        return 404, {"error": "部分错题不存在或无权访问"}
    if status in ("reviewed", "mastered"):
        missing = []
        for item in items:
            qid = question_id(db, student_id, item)
            if not get_note(db, student_id, item["source_type"], qid):
                missing.append({"source_type": item["source_type"],
                                "record_id": item["id"], "qid": qid})
        if missing:
            db.rollback()
            return 400, {"error": f"还有 {len(missing)} 道题未补录当时答案",
                         "need_answer": True, "missing": missing}
    for item in items:
        _write_status(db, student_id, item, status, sync_manual_status)
    db.commit()
    return 200, {"status": status, "count": len(items),
                 "message": f"已更新 {len(items)} 道错题"}
