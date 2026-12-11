"""Background service for generating lecture-scope tags and difficulty estimates."""

import json
import os


def generate_question_tags(db, teacher_id, lecture, keys, *, scope_items,
                           ai_endpoint, get_max_tokens, course_kg_nodes,
                           upload_path, page_list, analyze_question_tags,
                           scope_signature, get_generation, analysis_lock,
                           finish_operation, submit_task, auto_enqueue, logger):
    """Queue tag analysis and accept its writeback only for the same source/scope generation."""
    try:
        candidates = json.loads(lecture["scope_candidates"] or "[]")
    except (TypeError, ValueError):
        candidates = []
    picked = [{**item, "stem": item.get("combined_stem") or item.get("stem") or ""}
              for item in scope_items(candidates, keys)]
    if not picked:
        return 0, "没有找到勾选的题目，请重新生成题目清单"
    if not lecture["answer_pdf"]:
        return 0, "教师版标准答案缺失，无法生成知识点标签"
    api_url, api_key, model, error = ai_endpoint(teacher_id)
    if error:
        return 0, error
    max_tokens = get_max_tokens(teacher_id, "max_tokens_tagging")
    answer_pdf, answer_pages = lecture["answer_pdf"], lecture["answer_pages"]
    lecture_id, course_id = lecture["id"], lecture["course_id"]
    generated_scope = scope_signature(keys)
    generation = get_generation(lecture_id)
    course_node_names = [node["name"] for node in course_kg_nodes(db, course_id)]

    def runner(database, operation):
        try:
            rows, run_error = analyze_question_tags(
                upload_path(answer_pdf), picked, api_url, api_key, model,
                pages=page_list(answer_pages), usage_hook=operation["usage_hook"],
                max_tokens=max_tokens, candidate_nodes=course_node_names)
        except Exception as exc:  # noqa: BLE001
            finish_operation(operation, "failed", str(exc))
            logger.exception("生成知识点标签失败 lecture=%s", lecture_id)
            return
        if run_error:
            finish_operation(operation, "failed", run_error)
            return
        with analysis_lock:
            current = database.execute(
                "SELECT answer_pdf,answer_pages,scope_selected FROM lectures WHERE id=?",
                (lecture_id,)).fetchone()
            try:
                current_scope = json.loads(current["scope_selected"] or "[]") if current else []
            except (TypeError, ValueError):
                current_scope = []
            if (not current or get_generation(lecture_id) != generation
                    or (current["answer_pdf"] or "") != answer_pdf
                    or (current["answer_pages"] or "") != answer_pages
                    or set(map(str, current_scope)) != set(map(str, keys))
                    or scope_signature(current_scope) != generated_scope):
                finish_operation(operation, "failed",
                                 "答案、页码或作业范围已更改，已忽略过期知识点标签")
                return
            database.execute("DELETE FROM question_tags WHERE lecture_id=? AND source='ai'",
                             (lecture_id,))
            # Refresh AI estimates but preserve teacher-set manual difficulty overrides.
            database.execute("UPDATE question_assessments SET difficulty=NULL WHERE lecture_id=?",
                             (lecture_id,))
            database.execute("DELETE FROM question_assessments WHERE lecture_id=? "
                             "AND difficulty IS NULL AND manual_difficulty IS NULL", (lecture_id,))
            manual = {(str(row["question_no"]), row["tag"]) for row in database.execute(
                "SELECT question_no,tag FROM question_tags WHERE lecture_id=? AND source='manual'",
                (lecture_id,))}
            count = 0
            for row in rows:
                if row.get("difficulty") is not None:
                    database.execute(
                        "INSERT INTO question_assessments(lecture_id,question_key,question_no,difficulty) "
                        "VALUES(?,?,?,?) ON CONFLICT(lecture_id,question_key) DO UPDATE SET "
                        "question_no=excluded.question_no,difficulty=excluded.difficulty,"
                        "updated_at=CURRENT_TIMESTAMP",
                        (lecture_id, row["key"], row["no"], row["difficulty"]))
                seen = set()
                for tag in row["tags"]:
                    if tag in seen or (str(row["no"]), tag) in manual:
                        continue
                    seen.add(tag)
                    database.execute(
                        "INSERT INTO question_tags(lecture_id,question_key,question_no,tag,category,source) "
                        "VALUES(?,?,?,?,?,'ai')",
                        (lecture_id, row["key"], row["no"], tag, row["category"]))
                    count += 1
            database.execute("UPDATE lectures SET tags_generated_scope=? WHERE id=?",
                             (generated_scope, lecture_id))
            database.commit()
            finish_operation(operation, "success")
            logger.info("生成知识点标签 lecture=%s 题数=%s 标签数=%s",
                        lecture_id, len(rows), count)
        # Students who waited for tags can enter auto grading once this snapshot is ready.
        auto_enqueue(lecture_id)

    _operation, queue_error = submit_task(
        teacher_id, "question_tagging", model=model, runner=runner,
        course_id=course_id, lecture_id=lecture_id,
        dedup_key=f"question_tagging|{lecture_id}")
    if queue_error:
        return 0, queue_error
    return None, None
