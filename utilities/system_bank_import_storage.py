"""Atomic persistence for imported system-bank packages."""

import json
import logging
import os
import secrets
import shutil
from dataclasses import dataclass

from utilities import ai_marks

log = logging.getLogger("utilities.system_bank")


@dataclass(frozen=True)
class ImportResult:
    paper_id: int
    question_count: int
    duplicate: bool = False


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def save_import(db, root, staging, exam, questions, assets, pdfs,
                package_name, package_hash, content_hash, imported_by,
                *, reconcile_tag_index):
    """Write paper rows and move staged assets as one recoverable operation.

    The staging directory is moved only after all rows have been prepared. If
    commit fails after the move, both the transaction and moved directory are
    rolled back/removed. Tag reconciliation remains best-effort, matching the
    legacy importer contract.
    """
    storage_key = f"paper_{secrets.token_hex(16)}"
    destination = os.path.join(root, storage_key)
    moved = False
    try:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT id,question_count FROM system_bank_papers "
            "WHERE package_sha256=? OR content_hash=? OR source_content_hash=?",
            (package_hash, content_hash, content_hash)).fetchone()
        if existing:
            db.rollback()
            return ImportResult(existing[0], existing[1], True)
        values = dict(
            exam, **pdfs, question_count=len(questions), storage_key=storage_key,
            assets_json=_json([{key: asset[key] for key in ("name", "kind", "sha256")}
                               for asset in assets]),
            package_name=package_name, package_sha256=package_hash,
            content_hash=content_hash, source_content_hash=content_hash,
            imported_by=imported_by)
        cursor = db.execute(
            "INSERT INTO system_bank_papers(title,subject,year,exam_type,description,exam_date,full_score,"
            "question_count,storage_key,exam_pdf,answer_pdf,assets_json,package_name,package_sha256,content_hash,source_content_hash,imported_by,ai_marks) "
            "VALUES(:title,:subject,:year,:exam_type,:description,:exam_date,:full_score,:question_count,"
            ":storage_key,:exam_pdf,:answer_pdf,:assets_json,:package_name,:package_sha256,:content_hash,:source_content_hash,:imported_by,:ai_marks)",
            dict(values, ai_marks=ai_marks.dump(exam.get("ai_marks") or [])))
        paper_id = cursor.lastrowid
        for item in questions:
            question = item["data"]
            question_marks = ai_marks.dump(ai_marks.normalize(question.get("ai_marks")))
            cursor = db.execute(
                "INSERT INTO system_bank_questions(paper_id,source_key,ordinal,question_no,stem,answer,"
                "question_json,difficulty,difficulty_source,search_text,ai_marks) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (paper_id, question["key"], item["ordinal"], question["source_no"],
                 question["stem"], question["answer"], _json(question), item["difficulty"],
                 item["difficulty_source"], item["search_text"], question_marks))
            db.executemany(
                "INSERT INTO system_bank_question_tags(question_id,part_key,tag,category) "
                "VALUES(?,?,?,?)",
                [(cursor.lastrowid, *tag) for tag in item["tag_rows"]])
        # Canonical tag rows and ref counts are reconciled from persisted links;
        # a tag-index failure must not turn an otherwise valid import into loss.
        try:
            from utilities import tags as tag_index
            for item in questions:
                for _part_key, tag, category in item.get("tag_rows", []):
                    tag_index.get_or_create_tag(db, tag, category=category or "knowledge")
                tag_index.register_published_tag_aliases(
                    db, [item.get("data") or {}], exam.get("subject") or "")
            reconcile_tag_index(db)
        except Exception:
            log.exception("题库导入后同步 tags 主表失败（不影响导入本身）")
        if os.path.exists(destination):
            raise FileExistsError("系统题库附件目录冲突")
        os.rename(staging, destination)
        moved = True
        db.commit()
        return ImportResult(paper_id, len(questions))
    except BaseException:
        db.rollback()
        if moved:
            shutil.rmtree(destination)
        raise
