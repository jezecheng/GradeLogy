# -*- coding: utf-8 -*-
"""考试包工作台：按「教师 + 学科」惰性创建隐藏课程承载草稿。

草稿就是普通 exams 记录，只是所属课程带 workspace_owner_id，
因此现有考试路由、模板与 AI 分析链路可以完整复用。
"""
import hashlib
import json
import os

from utilities.exam_package import export_exam_package

WORKSPACE_PREFIX = "考试包工作台 · "
DEFAULT_SUBJECT = "物理"


class WorkspaceFlowError(ValueError):
    """A teacher action no longer matches the current workbench state."""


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


def load_scope(value):
    """Decode a workbench question list without trusting persisted JSON."""
    return _load_scope(value)


def create_draft(db, teacher_id, *, title, subject, description="", exam_date="", full_score=100):
    course = ensure_course(db, teacher_id, subject)
    cursor = db.execute(
        "INSERT INTO exams(course_id,title,description,exam_date,full_score,workspace_stage) "
        "VALUES(?,?,?,?,?,'uploaded')",
        (course["id"], title, description, exam_date, full_score))
    db.commit()
    return cursor.lastrowid


def structure_signature(exam, questions=None):
    """Hash reviewed structure and original inputs, excluding workflow metadata."""
    if questions is None:
        questions = _load_scope(exam["scope_candidates"] or "[]")

    def clean(nodes):
        result = []
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            item = {key: node.get(key) for key in (
                "key", "no", "source_no", "stem", "answer", "hint", "needs_image",
                "answer_needs_image", "stem_image", "stem_images", "answer_image", "answer_images",
                "answer_source") if key in node}
            item["subquestions"] = clean(node.get("subquestions") or [])
            result.append(item)
        return result

    payload = {"exam_pdf": exam["exam_pdf"] or "", "answer_pdf": exam["answer_pdf"] or "",
               "mode": exam["workspace_mode"] or "", "questions": clean(questions)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def _set_inputs_confirmed(questions):
    from utilities.exam_images import question_index
    for question, _parent in question_index(questions).values():
        question["confirmed"] = True
        question["inputs_confirmed"] = True


def apply_answer_decision(question, decision):
    """Apply a teacher's answer-conflict decision while retaining review provenance."""
    if decision not in ("keep_reference", "adopt_suggestion"):
        raise WorkspaceFlowError("请选择保留参考答案或采用 AI 修订建议")
    if decision != "adopt_suggestion":
        return
    review = question.get("answer_review") or {}
    suggestion = str(review.get("verified_answer") or "").strip()
    if not suggestion:
        raise WorkspaceFlowError("AI 没有提供可采用的修订答案")
    from utilities.exam_analysis import mark_edited
    mark_edited(question, "answer", suggestion)
    question["answer"] = suggestion
    question["answer_source"] = "ai_revised"
    question["manual_metadata_fields"] = list(dict.fromkeys(
        [*(question.get("manual_metadata_fields") or []), "answer"]))
    question.update(analysis_status="needs_review", confirmed=False, inputs_confirmed=False,
                    analysis_reason="已采用 AI 修订答案，请教师确认后发布")


def confirm_structure_inputs(db, exam, questions, upload_dir):
    """Validate the source/structure and atomically open the enrichment gate."""
    if exam["workspace_stage"] != "structure_review":
        raise WorkspaceFlowError("当前草稿不在结构审核阶段")
    if not isinstance(questions, list) or not questions:
        raise WorkspaceFlowError("请先完成文件解构并核对至少一道题目")
    from utilities.exam_images import question_index
    try:
        if not question_index(questions):
            raise ValueError()
    except (TypeError, ValueError):
        raise WorkspaceFlowError("题目层级无效，请修正后再确认") from None
    if not (exam["exam_pdf"] or "").strip():
        relative = f"course_{exam['course_id']}/exams/exam_{exam['id']}/exam.docx"
        if not os.path.isfile(os.path.join(upload_dir, *relative.split("/"))):
            raise WorkspaceFlowError("找不到原始试卷文件，请重新上传后解构")

    _set_inputs_confirmed(questions)
    signature = structure_signature(exam, questions)
    cursor = db.execute(
        "UPDATE exams SET scope_candidates=?,workspace_stage='generating',parse_status='queued',"
        "structure_confirmed_signature=? WHERE id=? AND workspace_stage='structure_review' "
        "AND COALESCE(scope_candidates,'')=?",
        (json.dumps(questions, ensure_ascii=False), signature, exam["id"],
         exam["scope_candidates"] or ""))
    if cursor.rowcount != 1:
        db.rollback()
        raise WorkspaceFlowError("草稿状态已变化，请刷新后重新核对")
    db.commit()
    return signature


def reset_structure_confirmation(db, exam_id):
    db.execute("UPDATE exams SET workspace_stage='structure_review',parse_status='structure_review',"
               "structure_confirmed_signature='' WHERE id=? AND workspace_stage='generating'",
               (exam_id,))
    db.commit()


def content_approval_issues(questions):
    """Return missing-content, answer-conflict and unreviewed question keys."""
    from utilities.exam_images import question_index
    leaves = [question for question, _parent in question_index(questions).values()
              if not question.get("subquestions")]
    missing = [str(q.get("no") or q.get("key") or "?") for q in leaves
               if q.get("analysis_status") not in ("done", "needs_review")
               or not all(str(q.get(field) or "").strip()
                          for field in ("stem", "answer", "solution", "method"))
               or not q.get("tags") or not q.get("method_tags")
               or q.get("difficulty") not in (1, 2, 3, 4, 5)]
    conflicts = [q for q in leaves if (q.get("answer_review") or {}).get("status")
                 in ("suspicious", "likely_wrong", "wrong")
                 and q.get("answer_decision") not in ("keep_reference", "adopt_suggestion")]
    unreviewed = [str(q.get("no") or q.get("key") or "?") for q in leaves
                  if q.get("analysis_status") == "needs_review" and not q.get("confirmed")]
    return {"missing": missing, "conflicts": conflicts, "unreviewed": unreviewed}


def mark_content_ready(db, exam_id, expected_scope):
    cursor = db.execute("UPDATE exams SET workspace_stage='ready',parse_status='done' "
                        "WHERE id=? AND workspace_stage='content_review' "
                        "AND COALESCE(scope_candidates,'')=?",
                        (exam_id, expected_scope or ""))
    if cursor.rowcount != 1:
        db.rollback()
        raise WorkspaceFlowError("资料状态已变化，请刷新后重新复核")
    db.commit()


def transfer_to_course(db, exam, target_course, upload_dir, teacher_id):
    """Copy an approved workbench exam into a course and sync only its published tags."""
    from utilities.exam_package import import_exam_package
    from utilities import tags as tag_index

    bundle = export_bundle(exam, exam["scope_candidates"] or "[]", upload_dir,
                           db=db, teacher_id=teacher_id)
    new_id, error = import_exam_package(bundle, upload_dir, target_course["id"], db,
                                        teacher_id=teacher_id)
    if error:
        db.rollback()
        raise WorkspaceFlowError(error)
    published = db.execute("SELECT scope_candidates FROM exams WHERE id=?", (new_id,)).fetchone()
    tag_index.sync_scope_candidates(
        db, scope_candidates=_load_scope(published["scope_candidates"] or "[]"),
        exam_id=new_id, source_label="published", subject=target_course["subject"] or "")
    db.commit()
    db.execute("UPDATE exams SET pushed_at=datetime('now','+8 hours'),pushed_kind='transfer' "
               "WHERE id=?", (exam["id"],))
    db.commit()
    return new_id


def publish_to_system_bank(db, exam, upload_dir, teacher_id, *, subject, year, exam_type):
    """Publish an approved workbench package to the system bank."""
    from utilities import system_bank

    bundle = export_bundle(exam, exam["scope_candidates"] or "[]", upload_dir,
                           db=db, teacher_id=teacher_id)
    db.commit()
    metadata = {"subject": subject, "year": year, "exam_type": exam_type,
                "title": exam["title"], "description": exam["description"] or ""}
    result = system_bank.import_zip_package(
        db, upload_dir, bundle, package_name=f"{exam['title']}.zip",
        imported_by=teacher_id, metadata=metadata)
    item = result.items[0] if result.items else None
    if item and item.status in ("imported", "duplicate"):
        db.execute("UPDATE exams SET pushed_at=datetime('now','+8 hours'),pushed_kind='publish',"
                   "workspace_stage='published' WHERE id=?", (exam["id"],))
        db.commit()
    return item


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
