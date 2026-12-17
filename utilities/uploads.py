# -*- coding: utf-8 -*-
"""附件落盘与文件访问白名单。

上传校验（扩展名 + 文件头魔数）、按课程/作业/学生分目录存储，以及学生可见文件
白名单都收在这里；app.py 的 /files 路由只负责登录与鉴权。

依赖方向：只依赖 config / db，不反向导入 app。
"""
import json
import os
import secrets
from werkzeug.utils import secure_filename

import config as cfg
from db import get_db
from utilities.time_utils import now_beijing

ALLOWED_EXT = {"png", "jpg", "jpeg", "webp", "pdf"}

# 文件头魔数：只靠扩展名过滤，改名的 HTML/脚本也能传进来，这里按内容再判一次
MAGIC_HEADS = {
    "pdf": (b"%PDF",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpg": (b"\xff\xd8\xff",),
    "jpeg": (b"\xff\xd8\xff",),
    "webp": (b"RIFF",),  # 需再检查 8~12 字节是否为 WEBP
}


def file_list(value):
    """submissions.file_path 兼容单文件与 JSON 数组（一次提交多张图片/多页）。"""
    if not value:
        return []
    text = str(value)
    if text.startswith("["):
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return [text]
        return [str(p) for p in data if p] if isinstance(data, list) else [text]
    return [text]


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXT


def _safe_upload_name(filename):
    """从原始文件名提取后缀，只清理主文件名，避免中文名称丢失扩展名。"""
    stem, dot, ext = (filename or "").rpartition(".")
    ext = ext.lower() if dot else "bin"
    return f"{secure_filename(stem) or 'file'}.{ext}", ext


def _upload_rel_dir(course_id, lecture_id, student_id=0):
    """附件在 uploads/ 下的相对目录：course/lecture[/student]。"""
    parts = [f"course_{course_id}", f"lecture_{lecture_id}"]
    if student_id:
        parts.append(f"student_{student_id}")
    return "/".join(parts)


def _upload_size(file_storage):
    size = file_storage.content_length
    if size is None:
        file_storage.stream.seek(0, os.SEEK_END)
        size = file_storage.stream.tell()
        file_storage.stream.seek(0)
    return size


def _validate_docx(file_storage):
    """DOCX 是 ZIP 容器；确认文件头与 word/document.xml 都存在。"""
    import zipfile

    file_storage.stream.seek(0)
    head = file_storage.stream.read(4)
    file_storage.stream.seek(0)
    if head != b"PK\x03\x04":
        raise ValueError("文件内容与扩展名不符，请重新导出后再上传")
    try:
        with zipfile.ZipFile(file_storage.stream) as archive:
            if "word/document.xml" not in archive.namelist():
                raise ValueError("这不是有效的 DOCX 文件，请重新导出后再上传")
    except (zipfile.BadZipFile, OSError):
        raise ValueError("这不是有效的 DOCX 文件，请重新导出后再上传") from None
    finally:
        file_storage.stream.seek(0)


def _validate_upload(file_storage, allow_docx=False, max_mb=None):
    """校验扩展名与文件头，返回安全的落盘文件名（此时尚未写入磁盘）。"""
    orig, ext = _safe_upload_name(file_storage.filename)
    if ext == "docx" and allow_docx:
        _validate_docx(file_storage)
    elif ext not in MAGIC_HEADS:
        raise ValueError("只支持 png / jpg / webp / pdf 文件")
    else:
        head = file_storage.stream.read(16)
        file_storage.stream.seek(0)
        if not any(head.startswith(sig) for sig in MAGIC_HEADS[ext]) or \
                (ext == "webp" and head[8:12] != b"WEBP"):
            raise ValueError("文件内容与扩展名不符，请重新导出后再上传")
    limit_mb = max_mb or cfg.get("MAX_UPLOAD_MB")
    if _upload_size(file_storage) > limit_mb * 1024 * 1024:
        raise ValueError(f"单个文件不能超过 {limit_mb}MB")
    return f"{now_beijing():%Y%m%d%H%M%S}_{secrets.token_hex(3)}_{orig}"


def save_upload(file_storage, course_id, lecture_id, student_id=0, filename=None):
    """按 course/lecture[/student] 分层保存附件，返回相对路径（用 / 分隔）。"""
    fname = filename or _validate_upload(file_storage)
    rel_dir = _upload_rel_dir(course_id, lecture_id, student_id)
    abs_dir = os.path.join(cfg.get("STORAGE_DIR"), *rel_dir.split("/"))
    os.makedirs(abs_dir, exist_ok=True)
    file_storage.save(os.path.join(abs_dir, fname))
    return f"{rel_dir}/{fname}"


CORRECTION_ALLOWED_EXT = {"png", "jpg", "jpeg", "webp"}
CORRECTION_MAX_SIZE_MB = 5


def _validate_correction_image(file_storage):
    """校验订正图片：格式 jpg/png/webp，大小 ≤5MB。"""
    orig, ext = _safe_upload_name(file_storage.filename)
    if ext not in CORRECTION_ALLOWED_EXT:
        raise ValueError("订正图片只支持 png / jpg / webp 格式")
    if ext not in MAGIC_HEADS:
        raise ValueError("订正图片只支持 png / jpg / webp 格式")
    head = file_storage.stream.read(16)
    file_storage.stream.seek(0)
    if not any(head.startswith(sig) for sig in MAGIC_HEADS[ext]) or \
            (ext == "webp" and head[8:12] != b"WEBP"):
        raise ValueError("文件内容与扩展名不符，请重新选择图片")
    size = file_storage.content_length
    if size is None:
        file_storage.stream.seek(0, os.SEEK_END)
        size = file_storage.stream.tell()
        file_storage.stream.seek(0)
    if size > CORRECTION_MAX_SIZE_MB * 1024 * 1024:
        raise ValueError(f"订正图片不能超过 {CORRECTION_MAX_SIZE_MB}MB")
    return f"{now_beijing():%Y%m%d%H%M%S}_{secrets.token_hex(3)}_{orig}"


def save_correction_image(file_storage, student_id):
    """保存错题订正图片到 corrections/student_<id>/ 目录。"""
    fname = _validate_correction_image(file_storage)
    rel_dir = f"corrections/student_{student_id}"
    abs_dir = os.path.join(cfg.get("STORAGE_DIR"), *rel_dir.split("/"))
    os.makedirs(abs_dir, exist_ok=True)
    file_storage.save(os.path.join(abs_dir, fname))
    return f"{rel_dir}/{fname}"


def save_student_manual_upload(file_storage, student_id):
    """保存学生自主录入题图/PDF；访问权限由 manual question 行归属授权。"""
    fname = _validate_upload(file_storage)
    rel_dir = f"manual_questions/student_{int(student_id)}"
    abs_dir = os.path.join(cfg.get("STORAGE_DIR"), *rel_dir.split("/"))
    os.makedirs(abs_dir, exist_ok=True)
    file_storage.save(os.path.join(abs_dir, fname))
    return f"{rel_dir}/{fname}"


def _student_files(uid):
    """学生可访问的文件白名单：自己的提交原件 + 自己提交下的题目裁剪图 + 所选课程的作业学生版讲义 + 自己的订正图片。

    教师版答案、未选课程的材料、他人作业一律不在集合内，避免知道路径就能下载。
    """
    db = get_db()
    paths = set()
    for r in db.execute("SELECT file_path FROM submissions WHERE student_id=?", (uid,)):
        for p in file_list(r["file_path"]):
            paths.add(os.path.normpath(p).replace("\\", "/"))
    for r in db.execute("SELECT q.image_path FROM questions q "
                        "JOIN submissions s ON s.id=q.submission_id "
                        "WHERE s.student_id=? AND q.image_path != ''", (uid,)):
        paths.add(os.path.normpath(r["image_path"]).replace("\\", "/"))
    for r in db.execute("""
            SELECT h.student_pdf FROM lectures h
            JOIN enrollments e ON e.course_id=h.course_id AND e.student_id=?
            WHERE h.student_pdf != ''""", (uid,)):
        paths.add(os.path.normpath(r["student_pdf"]).replace("\\", "/"))
    for r in db.execute("SELECT image_path FROM question_corrections "
                         "WHERE student_id=? AND image_path != ''", (uid,)):
        paths.add(os.path.normpath(r["image_path"]).replace("\\", "/"))
    for r in db.execute("SELECT answer_image_path FROM student_wrong_question_notes "
                         "WHERE student_id=? AND answer_image_path != ''", (uid,)):
        paths.add(os.path.normpath(r["answer_image_path"]).replace("\\", "/"))
    for r in db.execute("SELECT image_path FROM student_manual_wrong_questions "
                         "WHERE student_id=? AND image_path != ''", (uid,)):
        paths.add(os.path.normpath(r["image_path"]).replace("\\", "/"))
    return paths


def can_read_file(db, user, filename):
    """按数据库中的资源归属授权；文件名和目录名本身不授予权限。"""
    if user["role"] == "admin":
        return True
    wanted = os.path.normpath(filename).replace("\\", "/")
    if user["role"] == "student":
        return wanted in _student_files(user["id"])
    if user["role"] != "teacher":
        return False
    uid = user["id"]
    if cfg.get("TEMPORARY_GLOBAL_TEACHER_ACCESS", True):
        scope = "SELECT id FROM courses"
        scope_params = ()
        graph_scope = "SELECT id FROM knowledge_graphs"
        graph_params = ()
    else:
        scope = ("SELECT c.id FROM courses c WHERE c.teacher_id=? OR EXISTS "
                 "(SELECT 1 FROM course_teachers ct WHERE ct.course_id=c.id AND ct.teacher_id=?)")
        scope_params = (uid, uid)
        graph_scope = ("SELECT k.id FROM knowledge_graphs k WHERE k.created_by=? OR EXISTS "
                       "(SELECT 1 FROM kg_members km WHERE km.graph_id=k.id AND km.user_id=?)")
        graph_params = (uid, uid)
    paths = set()
    for row in db.execute(
            f"SELECT student_pdf,answer_pdf FROM lectures WHERE course_id IN ({scope})",
            scope_params):
        paths.update(p for p in row if p)
    for row in db.execute(
            f"SELECT s.file_path FROM submissions s JOIN lectures l ON l.id=s.lecture_id "
            f"WHERE l.course_id IN ({scope})", scope_params):
        paths.update(file_list(row["file_path"]))
    for row in db.execute(
            f"SELECT q.image_path FROM questions q JOIN submissions s ON s.id=q.submission_id "
            f"JOIN lectures l ON l.id=s.lecture_id WHERE l.course_id IN ({scope})",
            scope_params):
        if row["image_path"]:
            paths.add(row["image_path"])
    for row in db.execute(
            f"SELECT exam_pdf,answer_pdf,scope_candidates FROM exams WHERE course_id IN ({scope})",
            scope_params):
        paths.update(p for p in (row["exam_pdf"], row["answer_pdf"]) if p)
        try:
            candidates = json.loads(row["scope_candidates"] or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(candidates, list):
            continue
        for parent in candidates:
            if not isinstance(parent, dict):
                continue
            parts = parent.get("subquestions") or []
            for question in [parent] + (parts if isinstance(parts, list) else []):
                if not isinstance(question, dict):
                    continue
                paths.update(question[field] for field in ("stem_image", "answer_image")
                             if isinstance(question.get(field), str) and question[field])
                for field in ("stem_images", "answer_images"):
                    values = question.get(field)
                    if isinstance(values, list):
                        paths.update(p for p in values if isinstance(p, str) and p)
    # 考试学生答卷：exam_scores.answer_sheet
    for row in db.execute(
            f"SELECT s.answer_sheet FROM exam_scores s "
            f"JOIN exams e ON e.id=s.exam_id WHERE e.course_id IN ({scope})",
            scope_params):
        if row["answer_sheet"]:
            paths.add(row["answer_sheet"])
    for row in db.execute(
            "SELECT m.stored_name FROM kg_materials m JOIN knowledge_graphs k ON k.id=m.graph_id "
            f"WHERE k.id IN ({graph_scope})", graph_params):
        paths.add(row["stored_name"])
    return wanted in {os.path.normpath(p).replace("\\", "/") for p in paths}
