"""Transactional deletion of selected system-bank mothers and child parts."""

import json

from utilities.system_bank_errors import PackageError


def remove_selected_parts(question, selected_keys, removed_keys, *, walk_parts):
    """Remove matching descendant subtrees and collect every removed part key."""
    kept = []
    for child in question.get("subquestions") or []:
        if child.get("key") in selected_keys:
            removed_keys.update(part["key"] for part in walk_parts(child))
            continue
        remove_selected_parts(child, selected_keys, removed_keys, walk_parts=walk_parts)
        kept.append(child)
    question["subquestions"] = kept


def delete_questions(db, paper_id, selected, *, deleted_by, expected_version,
                    services):
    """Delete explicitly selected mothers/parts while preserving IDs and reviews."""
    if db.in_transaction:
        raise RuntimeError("删除题库题目之前必须先提交已有事务")
    services["require_editor"](db, deleted_by)
    if not isinstance(selected, (list, tuple)) or not 1 <= len(selected) <= 100:
        raise PackageError("请明确选择 1～100 道母题或小问")
    if any(not isinstance(value, str) or len(value) > 140 for value in selected):
        raise PackageError("题目选择无效")
    try:
        db.execute("BEGIN IMMEDIATE")
        services["require_editor"](db, deleted_by)
        paper = services["get_paper"](db, paper_id)
        if paper is None:
            raise LookupError("试卷不存在")
        services["check_version"](paper, expected_version)
        services["ensure_editable"](paper)
        rows = db.execute(
            "SELECT id,question_json FROM system_bank_questions "
            "WHERE paper_id=? ORDER BY ordinal", (paper_id,)).fetchall()
        raw = {row["id"]: json.loads(row["question_json"]) for row in rows}
        targets = {}
        for question_id, mother in raw.items():
            targets[f"mother:{question_id}"] = ("mother", question_id, mother)
            for part in services["walk_parts"](mother):
                if part is not mother:
                    targets[f"part:{part['key']}"] = ("part", question_id, part)
        if not set(selected).issubset(targets):
            raise PackageError("所选母题或小问不属于当前页面的试卷/母题")

        delete_mother_ids, delete_parts = set(), {}
        for value in dict.fromkeys(selected):
            kind, question_id, part = targets[value]
            if kind == "mother":
                delete_mother_ids.add(question_id)
            else:
                delete_parts.setdefault(question_id, set()).add(part["key"])
        remaining = [question_id for question_id in raw
                     if question_id not in delete_mother_ids]
        if not remaining:
            raise PackageError("不能删除试卷的全部母题，请至少保留一道母题")

        deleted_parts = 0
        for question_id, keys in delete_parts.items():
            if question_id in delete_mother_ids:
                continue
            removed_keys = set()
            remove_selected_parts(raw[question_id], keys, removed_keys,
                                  walk_parts=services["walk_parts"])
            if not removed_keys:
                continue
            deleted_parts += len(removed_keys)
            item = services["normalize_questions"]([raw[question_id]])[0]
            question = item["data"]
            db.execute(
                "UPDATE system_bank_questions SET question_no=?,stem=?,answer=?,question_json=?,"
                "difficulty=?,difficulty_source=?,search_text=?,updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND paper_id=?",
                (question["source_no"], question["stem"], question["answer"],
                 services["json_dump"](question), item["difficulty"],
                 item["difficulty_source"], item["search_text"], question_id, paper_id))
            db.execute("DELETE FROM system_bank_question_tags WHERE question_id=?",
                       (question_id,))
            db.executemany(
                "INSERT INTO system_bank_question_tags(question_id,part_key,tag,category) "
                "VALUES(?,?,?,?)",
                [(question_id, *tag) for tag in item["tag_rows"]])
            # Shrink student-selected part snapshots alongside deleted subtrees.
            for review in db.execute(
                    "SELECT id,selected_parts FROM student_bank_question_reviews "
                    "WHERE question_id=?", (question_id,)):
                try:
                    parts = json.loads(review["selected_parts"] or "[]")
                except (TypeError, ValueError):
                    parts = []
                if not isinstance(parts, list):
                    continue
                kept = [key for key in parts if str(key) not in removed_keys]
                if len(kept) != len(parts):
                    db.execute(
                        "UPDATE student_bank_question_reviews SET selected_parts=?,"
                        "updated_at=CURRENT_TIMESTAMP WHERE id=?",
                        (services["json_dump"](kept), review["id"]))
        for question_id in delete_mother_ids:
            db.execute("DELETE FROM student_bank_question_reviews WHERE question_id=?",
                       (question_id,))
            db.execute("DELETE FROM system_bank_question_tags WHERE question_id=?",
                       (question_id,))
            db.execute("DELETE FROM system_bank_questions WHERE id=? AND paper_id=?",
                       (question_id, paper_id))
        current = services["get_paper"](db, paper_id)
        if current is None:
            raise LookupError("试卷不存在")
        version = services["metadata_content_hash"](db, current)
        db.execute(
            "UPDATE system_bank_papers SET question_count=?,content_hash=?,"
            "updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (len(remaining), version, paper_id))
        services["reconcile_tag_index"](db)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return {"deleted_mothers": len(delete_mother_ids),
            "deleted_parts": deleted_parts,
            "remaining_mothers": len(remaining), "version": version}
