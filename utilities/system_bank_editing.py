"""Transactional coordination for system-bank paper/question edits."""

import os
import tempfile
from contextlib import nullcontext

from utilities.system_bank_errors import PackageError


def edit_material(db, upload_dir, paper_id, metadata_changes, edited_by,
                 expected_version, *, question_id=None, changes=None,
                 uploads=None, services):
    """Edit metadata or one mother question with optimistic/atomic safeguards."""
    if db.in_transaction:
        raise RuntimeError("系统题库编辑前必须先提交已有事务")
    services["require_editor"](db, edited_by)
    paper = services["get_paper"](db, paper_id)
    if paper is None:
        raise LookupError("试卷不存在")
    services["check_version"](paper, expected_version)
    services["ensure_editable"](paper)
    exam = services["metadata"](dict(paper, **metadata_changes), {})
    rows, questions = services["editable_questions"](db, paper_id)
    directory, assets, hashes = services["material_assets"](paper, upload_dir)
    target_index, parts = None, {}
    if question_id is not None:
        target_index = next((i for i, row in enumerate(rows)
                             if row["id"] == question_id), None)
        if target_index is None:
            raise LookupError("母题不存在")
        parts = services["apply_question_changes"](questions[target_index], changes)

    context = (tempfile.TemporaryDirectory(prefix=".edit_", dir=os.path.dirname(directory))
               if uploads else nullcontext(None))
    with context as staging:
        new_assets = services["prepare_edit_images"](parts, uploads, staging) if uploads else []
        if new_assets:
            services["invalidate_generated"](questions[target_index])
        assets.extend(new_assets)
        hashes.update({asset["name"]: asset["sha256"] for asset in new_assets})
        normalized = services["questions"](questions)
        content_hash = services["content_hash"](exam, normalized, hashes)
        moved = []
        try:
            db.execute("BEGIN IMMEDIATE")
            services["require_editor"](db, edited_by)
            current = services["get_paper"](db, paper_id)
            services["check_version"](current, expected_version)
            services["ensure_editable"](current)
            if db.execute(
                    "SELECT 1 FROM system_bank_papers WHERE id<>? AND "
                    "(content_hash=? OR source_content_hash=?)",
                    (paper_id, content_hash, content_hash)).fetchone():
                raise PackageError("修改后的试卷与题库已有资料重复，未保存本次修改")
            if target_index is not None:
                item = normalized[target_index]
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
            db.execute(
                "UPDATE system_bank_papers SET title=:title,subject=:subject,year=:year,"
                "exam_type=:exam_type,description=:description,exam_date=:exam_date,"
                "full_score=:full_score,assets_json=:assets_json,content_hash=:content_hash,"
                "updated_at=CURRENT_TIMESTAMP WHERE id=:id",
                dict(exam, assets_json=services["json_dump"](assets),
                     content_hash=content_hash, id=paper_id))
            for asset in new_assets:
                path = os.path.join(directory, asset["name"])
                if os.path.lexists(path):
                    raise FileExistsError("题库附图名称冲突")
                os.rename(os.path.join(staging, asset["name"]), path)
                moved.append(path)
            services["reconcile_tag_index"](db)
            db.commit()
        except BaseException:
            db.rollback()
            for path in moved:
                os.remove(path)
            raise
    return services["get_paper"](db, paper_id)
