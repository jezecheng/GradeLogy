# -*- coding: utf-8 -*-
"""考试包工作台：按「教师 + 学科」惰性创建隐藏课程承载草稿。

草稿就是普通 exams 记录，只是所属课程带 workspace_owner_id，
因此现有考试路由、模板与 AI 分析链路可以完整复用。
"""
import json
import os

from utilities.exam_package import export_exam_package

WORKSPACE_PREFIX = "考试包工作台 · "
DEFAULT_SUBJECT = "物理"


def is_workspace_course(course):
    """隐藏工作台课程返回 True；普通课程返回 False。"""
    if not course:
        return False
    try:
        return int(course["workspace_owner_id"] or 0) > 0
    except (KeyError, IndexError, TypeError, ValueError):
        return False


def workspace_course_id(db, teacher_id, subject):
    row = db.execute(
        "SELECT id FROM courses WHERE workspace_owner_id=? AND subject=? ORDER BY id LIMIT 1",
        (teacher_id, subject)).fetchone()
    return row["id"] if row else 0


def ensure_course(db, teacher_id, subject):
    """取得（必要时创建）该教师指定学科的工作台隐藏课程。"""
    subject = (subject or "").strip() or DEFAULT_SUBJECT
    row = db.execute(
        "SELECT * FROM courses WHERE workspace_owner_id=? AND subject=? ORDER BY id LIMIT 1",
        (teacher_id, subject)).fetchone()
    if row:
        return row
    cursor = db.execute(
        "INSERT INTO courses(name,subject,description,teacher_id,workspace_owner_id) "
        "VALUES(?,?,?,?,?)",
        (WORKSPACE_PREFIX + subject, subject, "考试包工作台自动创建的隐藏课程",
         teacher_id, teacher_id))
    db.execute("INSERT OR IGNORE INTO course_teachers(course_id,teacher_id) VALUES(?,?)",
               (cursor.lastrowid, teacher_id))
    db.commit()
    return db.execute("SELECT * FROM courses WHERE id=?", (cursor.lastrowid,)).fetchone()


def _load_scope(value):
    try:
        data = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return data if isinstance(data, list) else []


def question_count(questions):
    """统计可批改项数量：有小问按小问计，无小问按母题计。"""
    total = 0
    for item in questions or []:
        if not isinstance(item, dict):
            continue
        subs = item.get("subquestions") or []
        total += len(subs) if subs else 1
    return total


def draft_status(draft):
    stage = (draft.get("workspace_stage") or "").strip()
    if stage == "generating":
        return "generating"
    if stage in ("structure_review", "content_review", "ready"):
        return stage
    status = (draft.get("parse_status") or "").strip()
    if status == "generating":
        return "generating"
    if status in ("queued", "running"):
        return "parsing"
    if (draft.get("parse_error") or "").strip():
        return "failed"
    if status == "done":
        return "done"
    if not draft.get("has_source"):
        return "empty"
    return "incomplete"


def list_drafts(db, teacher_id, upload_dir=""):
    """返回该教师全部工作台草稿，按新到旧排序。"""
    rows = db.execute(
        "SELECT e.id,e.title,e.description,e.exam_date,e.full_score,e.parse_status,"
        "e.parse_error,e.scope_candidates,e.exam_pdf,e.answer_pdf,e.created_at,"
        "e.pushed_at,e.pushed_kind,e.workspace_stage,"
        "c.id AS course_id,c.subject AS subject "
        "FROM exams e JOIN courses c ON c.id=e.course_id "
        "WHERE c.workspace_owner_id=? ORDER BY e.id DESC", (teacher_id,)).fetchall()
    drafts = []
    for row in rows:
        item = dict(row)
        questions = _load_scope(item.pop("scope_candidates", ""))
        # DOCX 不写入 exam_pdf，用确定性文件名判断是否已上传过源文件。
        rel_dir = f"course_{item['course_id']}/exams/exam_{item['id']}"
        docx_path = os.path.join(upload_dir, *rel_dir.split("/"), "exam.docx") if upload_dir else ""
        item["has_source"] = bool((item.get("exam_pdf") or "").strip()) or bool(
            docx_path and os.path.isfile(docx_path))
        item["question_count"] = question_count(questions)
        item["has_questions"] = bool(questions)
        item["status"] = draft_status(item)
        item["pushed"] = bool((item.get("pushed_at") or "").strip())
        drafts.append(item)
    return drafts


def export_bundle(exam, questions, upload_dir, db=None, teacher_id=None):
    """把草稿导出为考试资料包 ZIP 字节；课程导入与系统题库导入共用。"""
    if isinstance(questions, str):
        questions = _load_scope(questions)
    return export_exam_package(exam, questions, upload_dir, db=db, teacher_id=teacher_id)
