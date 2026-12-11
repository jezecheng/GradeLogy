"""Transactional whole-paper deletion and attachment quarantine handling."""

import logging
import os
import re
import secrets
import shutil

from utilities.system_bank_errors import EditConflict, PackageError

log = logging.getLogger("gradelogy.system")


def delete_paper(db, upload_dir, paper_id, *, deleted_by, confirmed_title,
                 require_editor, get_paper, reconcile_tag_index):
    """Delete a paper only after exact-title/admin checks and recoverable staging."""
    if db.in_transaction:
        raise RuntimeError("删除题库试卷前必须先提交已有事务")
    require_editor(db, deleted_by)
    actor = db.execute("SELECT role FROM users WHERE id=? AND active=1", (deleted_by,)).fetchone()
    if not actor or actor["role"] != "admin":
        raise PackageError("只有管理员可以删除系统题库整卷")
    paper = get_paper(db, paper_id)
    if paper is None:
        raise LookupError("试卷不存在")
    if not isinstance(confirmed_title, str) or confirmed_title != paper["title"]:
        raise PackageError("请输入与试卷标题完全一致的文字以确认删除")

    root = os.path.abspath(os.path.join(upload_dir, "system_bank"))
    if os.path.islink(root):
        raise PackageError("题库附件根目录无效，拒绝删除")
    if not re.fullmatch(r"paper_[0-9a-f]{32}", paper["storage_key"]):
        raise PackageError("题库附件目录无效，拒绝删除")
    directory = os.path.join(root, paper["storage_key"])
    if os.path.islink(directory) or (os.path.lexists(directory) and
                                     (not os.path.isdir(directory) or
                                      os.path.realpath(directory) != directory)):
        raise PackageError("题库附件目录无效，拒绝删除")
    if os.path.commonpath((root, directory)) != root:
        raise PackageError("题库附件目录越界，拒绝删除")

    quarantined = None
    try:
        db.execute("BEGIN IMMEDIATE")
        require_editor(db, deleted_by)
        current = get_paper(db, paper_id)
        if current is None:
            raise LookupError("试卷不存在")
        if current["title"] != confirmed_title:
            raise EditConflict("试卷标题已变化，请刷新后重新确认删除")
        if current["workflow_status"] in {
                "parse_queued", "parsing", "generation_queued", "generating"}:
            raise EditConflict("试卷正在解构或生成资料；请等待任务结束后再删除")
        if os.path.lexists(directory):
            quarantine = os.path.join(root, ".delete_" + secrets.token_hex(16))
            os.rename(directory, quarantine)
            quarantined = quarantine
        # Keep explicit dependent deletes for SQLite connections without FK enforcement.
        db.execute("DELETE FROM student_bank_question_reviews WHERE question_id IN "
                   "(SELECT id FROM system_bank_questions WHERE paper_id=?)", (paper_id,))
        db.execute("DELETE FROM system_bank_question_tags WHERE question_id IN "
                   "(SELECT id FROM system_bank_questions WHERE paper_id=?)", (paper_id,))
        db.execute("DELETE FROM system_bank_questions WHERE paper_id=?", (paper_id,))
        cursor = db.execute("DELETE FROM system_bank_papers WHERE id=?", (paper_id,))
        if cursor.rowcount != 1:
            raise LookupError("试卷不存在")
        reconcile_tag_index(db)
        db.commit()
    except BaseException:
        db.rollback()
        if quarantined and os.path.lexists(quarantined):
            os.rename(quarantined, directory)
        raise

    if quarantined:
        try:
            shutil.rmtree(quarantined)
        except OSError:
            log.exception("系统题库附件清理失败 paper=%s path=%s", paper_id, quarantined)
            return False
    return True
