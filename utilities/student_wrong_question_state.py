"""Cross-source state changes for a student's unified wrong-question notebook."""

import json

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


def dismiss_items(db, student_id, items, action, *, item_exists,
                  undo_payload, sync_manual_status):
    """Dismiss notebook entries or restore a source snapshot within its undo window."""
    db.execute("BEGIN IMMEDIATE")
    db.execute("DELETE FROM student_wrong_question_undo WHERE created_at<datetime('now','-5 seconds')")
    snapshots = {}
    if action == "restore":
        valid = True
        for item in items:
            source, record_id = item["source_type"], item["id"]
            if source == "manual":
                restored = db.execute(
                    "SELECT 1 FROM student_manual_wrong_questions WHERE id=? AND student_id=? "
                    "AND dismissed=1 AND updated_at>=datetime('now','-5 seconds')",
                    (record_id, student_id)).fetchone()
                valid = bool(restored) and valid
            elif source == "homework":
                valid = bool(item_exists(db, student_id, item)) and valid
            else:
                snapshot = undo_payload(db, student_id, item)
                snapshots[(source, record_id)] = snapshot
                valid = (snapshot is not None) and valid
    else:
        valid = all(item_exists(db, student_id, item) for item in items)
    if not valid:
        db.rollback()
        return 404, {"error": "部分错题不存在、撤销已过期或无权访问"}

    for item in items:
        source, record_id = item["source_type"], item["id"]
        if source in ("homework", "manual"):
            if action == "dismiss":
                if source == "homework":
                    db.execute(
                        "INSERT INTO student_question_reviews(student_id,question_id,dismissed,updated_at) "
                        "VALUES(?,?,1,CURRENT_TIMESTAMP) ON CONFLICT(student_id,question_id) "
                        "DO UPDATE SET dismissed=1,updated_at=CURRENT_TIMESTAMP",
                        (student_id, record_id))
                else:
                    db.execute("UPDATE student_manual_wrong_questions SET dismissed=1,"
                               "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                               (record_id, student_id))
            elif source == "homework":
                db.execute("UPDATE student_question_reviews SET dismissed=0,updated_at=CURRENT_TIMESTAMP "
                           "WHERE student_id=? AND question_id=?", (student_id, record_id))
            else:
                db.execute("UPDATE student_manual_wrong_questions SET dismissed=0,"
                           "updated_at=CURRENT_TIMESTAMP WHERE id=? AND student_id=?",
                           (record_id, student_id))
            if source == "manual":
                sync_manual_status(db, student_id, record_id)
        elif action == "restore":
            table = "student_bank_question_reviews" if source == "bank" else "student_exam_question_reviews"
            snapshot = snapshots[(source, record_id)]
            columns = tuple(snapshot)
            placeholders = ",".join("?" for _ in columns)
            db.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})",
                       tuple(snapshot[column] for column in columns))
            db.execute("DELETE FROM student_wrong_question_undo WHERE student_id=? "
                       "AND source_type=? AND original_id=?", (student_id, source, record_id))
        else:
            table = "student_bank_question_reviews" if source == "bank" else "student_exam_question_reviews"
            saved = db.execute(f"SELECT * FROM {table} WHERE id=? AND student_id=?",
                               (record_id, student_id)).fetchone()
            db.execute("INSERT INTO student_wrong_question_undo(student_id,source_type,original_id,payload_json) "
                       "VALUES(?,?,?,?) ON CONFLICT(student_id,source_type,original_id) DO UPDATE SET "
                       "payload_json=excluded.payload_json,created_at=CURRENT_TIMESTAMP",
                       (student_id, source, record_id, json.dumps(dict(saved), ensure_ascii=False)))
            db.execute(f"DELETE FROM {table} WHERE id=? AND student_id=?", (record_id, student_id))
    db.commit()
    message = f"成功{'移出' if action == 'dismiss' else '恢复'} {len(items)} 道错题"
    return 200, {"count": len(items), "message": message}


def save_answer_note(db, student_id, item, payload, image_file, *, item_exists,
                     question_id, get_note, note_key, note_payload, save_image):
    """Persist a student's answer recall for any currently visible notebook source."""
    if not item_exists(db, student_id, item):
        return 404, {"error": "找不到该题目或无权访问"}
    qid = question_id(db, student_id, item)
    if not qid:
        return 404, {"error": "题目已失效，请刷新后重试"}
    student_answer = str(payload.get("student_answer") or "").strip()[:5000]
    error_reason = str(payload.get("error_reason") or "").strip()[:1000]
    recall_status = payload.get("recall_status") or "remembered"
    figure_complexity = payload.get("figure_complexity") or "unknown"
    if recall_status not in ("remembered", "unsure", "blank"):
        return 400, {"error": "回忆状态无效"}
    if figure_complexity not in ("unknown", "none", "simple", "complex"):
        return 400, {"error": "图形情况无效"}
    existing = get_note(db, student_id, item["source_type"], qid)
    image_path = existing["answer_image_path"] if existing else ""
    if image_file and image_file.filename:
        try:
            image_path = save_image(image_file, student_id)
        except ValueError as exc:
            return 400, {"error": str(exc)}
    if recall_status == "remembered" and not student_answer and not image_path:
        return 400, {"error": "请填写当时的答案或上传照片；如果记不清，请选择“记得不太清楚”或“当时不会 / 空白”"}
    db.execute(
        "INSERT INTO student_wrong_question_notes(student_id,source_type,source_key,"
        "student_answer,answer_image_path,recall_status,figure_complexity,error_reason) "
        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(student_id,source_type,source_key) DO UPDATE SET "
        "student_answer=excluded.student_answer,answer_image_path=excluded.answer_image_path,"
        "recall_status=excluded.recall_status,figure_complexity=excluded.figure_complexity,"
        "error_reason=excluded.error_reason,updated_at=CURRENT_TIMESTAMP",
        (student_id, item["source_type"], note_key(item["source_type"], qid),
         student_answer, image_path, recall_status, figure_complexity, error_reason))
    db.commit()
    note = get_note(db, student_id, item["source_type"], qid)
    return 200, {"note": note_payload(note), "message": "已保存我的答案"}


def set_homework_review(db, student_id, question_id, status):
    """Legacy form endpoint: update the same homework review state as the unified card."""
    db.execute(
        "INSERT INTO student_question_reviews(student_id,question_id,status,mastered_at,updated_at) "
        "VALUES(?,?,?,CASE WHEN ?='mastered' THEN CURRENT_TIMESTAMP ELSE NULL END,CURRENT_TIMESTAMP) "
        "ON CONFLICT(student_id,question_id) DO UPDATE SET "
        "status=excluded.status,mastered_at=excluded.mastered_at,updated_at=CURRENT_TIMESTAMP",
        (student_id, question_id, status, status))
    db.commit()


def add_correction(db, student_id, question_id, content, image_path):
    db.execute(
        "INSERT INTO question_corrections(question_id, student_id, content, image_path) "
        "VALUES(?, ?, ?, ?)",
        (question_id, student_id, content or None, image_path or None))
    db.commit()


def list_corrections(db, student_id, question_id):
    return db.execute(
        "SELECT id, content, image_path, created_at FROM question_corrections "
        "WHERE question_id=? AND student_id=? ORDER BY created_at DESC",
        (question_id, student_id)).fetchall()


def mark_homework_mastered(db, student_id, question_id):
    db.execute(
        "INSERT INTO student_question_reviews(student_id,question_id,status,mastered_at,updated_at) "
        "VALUES(?,?,'mastered',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP) "
        "ON CONFLICT(student_id,question_id) DO UPDATE SET "
        "status='mastered',mastered_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP",
        (student_id, question_id))
    db.commit()
