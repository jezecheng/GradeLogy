# -*- coding: utf-8 -*-
"""考试数据包导入导出功能。

导出 ZIP 包含：
- manifest.json: 考试元数据和题目结构
- exam.pdf: 原始试卷 PDF（如有）
- answer.pdf: 原始答案 PDF（如有）
- images/: 所有题目附图
"""

import io
import json
import os
import re
import shutil
import zipfile
from datetime import datetime


MANIFEST_VERSION = "1.0"


def export_exam_package(exam, questions, upload_dir):
    """导出考试为 ZIP 包。
    
    Args:
        exam: 考试记录（dict 或 sqlite3.Row）
        questions: 题目结构列表（scope_candidates）
        upload_dir: 上传文件目录
        
    Returns:
        bytes: ZIP 文件内容
    """
    exam_dict = dict(exam) if hasattr(exam, 'keys') else exam
    
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        # 收集所有图片路径
        image_files = set()
        _collect_images(questions, image_files)
        
        # 构建 manifest
        manifest = {
            "version": MANIFEST_VERSION,
            "export_time": datetime.now().isoformat(),
            "exam": {
                "title": exam_dict.get("title", ""),
                "description": exam_dict.get("description", ""),
                "exam_date": exam_dict.get("exam_date", ""),
                "full_score": exam_dict.get("full_score", 100),
                "parse_status": exam_dict.get("parse_status", ""),
            },
            "files": {
                "exam_pdf": exam_dict.get("exam_pdf") or None,
                "answer_pdf": exam_dict.get("answer_pdf") or None,
            },
            "questions": questions,
            "images": list(image_files),
        }
        
        # 写入 manifest
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        
        # 写入 PDF 文件
        for key in ("exam_pdf", "answer_pdf"):
            pdf_name = exam_dict.get(key)
            if pdf_name:
                pdf_path = os.path.join(upload_dir, pdf_name)
                if os.path.exists(pdf_path):
                    zf.write(pdf_path, pdf_name)
        
        # 写入图片文件
        for img_path in image_files:
            full_path = os.path.join(upload_dir, img_path)
            if os.path.exists(full_path):
                zf.write(full_path, f"images/{os.path.basename(img_path)}")
    
    buffer.seek(0)
    return buffer.getvalue()


def _collect_images(questions, image_set):
    """递归收集题目中的所有图片路径。"""
    for q in questions:
        # 题干图片
        for key in ("stem_images", "stem_image"):
            imgs = q.get(key)
            if imgs:
                if isinstance(imgs, str):
                    image_set.add(imgs)
                elif isinstance(imgs, list):
                    image_set.update(imgs)
        
        # 答案图片
        for key in ("answer_images", "answer_image"):
            imgs = q.get(key)
            if imgs:
                if isinstance(imgs, str):
                    image_set.add(imgs)
                elif isinstance(imgs, list):
                    image_set.update(imgs)
        
        # 子题
        subs = q.get("subquestions")
        if subs:
            _collect_images(subs, image_set)


def import_exam_package(zip_data, upload_dir, course_id, db):
    """从 ZIP 包导入考试。
    
    Args:
        zip_data: ZIP 文件内容（bytes 或文件对象）
        upload_dir: 上传文件目录
        course_id: 目标课程 ID
        db: 数据库连接
        
    Returns:
        tuple: (exam_id, error_message)
    """
    try:
        if isinstance(zip_data, bytes):
            zip_data = io.BytesIO(zip_data)
        
        with zipfile.ZipFile(zip_data, 'r') as zf:
            # 读取 manifest
            try:
                manifest_data = zf.read("manifest.json")
                manifest = json.loads(manifest_data.decode('utf-8'))
            except (KeyError, json.JSONDecodeError) as e:
                return None, f"无效的考试包：manifest.json 读取失败 ({e})"
            
            # 验证版本
            version = manifest.get("version", "")
            if not version:
                return None, "无效的考试包：缺少版本信息"
            
            exam_info = manifest.get("exam", {})
            files_info = manifest.get("files", {})
            questions = manifest.get("questions", [])
            images = manifest.get("images", [])
            
            # 生成新文件名前缀（避免冲突）
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            prefix = f"import_{timestamp}_"
            
            # 提取 PDF 文件
            new_exam_pdf = None
            new_answer_pdf = None
            
            for key, new_key_ref in [("exam_pdf", "new_exam_pdf"), ("answer_pdf", "new_answer_pdf")]:
                old_name = files_info.get(key)
                if old_name and old_name in zf.namelist():
                    new_name = prefix + os.path.basename(old_name)
                    target_path = os.path.join(upload_dir, new_name)
                    with zf.open(old_name) as src, open(target_path, 'wb') as dst:
                        dst.write(src.read())
                    if key == "exam_pdf":
                        new_exam_pdf = new_name
                    else:
                        new_answer_pdf = new_name
            
            # 提取图片文件并更新引用
            image_mapping = {}  # 旧路径 -> 新路径
            for img_path in images:
                old_basename = os.path.basename(img_path)
                zip_path = f"images/{old_basename}"
                if zip_path in zf.namelist():
                    new_name = prefix + old_basename
                    target_path = os.path.join(upload_dir, new_name)
                    with zf.open(zip_path) as src, open(target_path, 'wb') as dst:
                        dst.write(src.read())
                    image_mapping[img_path] = new_name
            
            # 更新题目中的图片引用
            _update_image_refs(questions, image_mapping)
            
            # 创建考试记录
            title = exam_info.get("title", "导入的考试")
            # 如果标题已存在，添加时间后缀
            existing = db.execute(
                "SELECT id FROM exams WHERE course_id=? AND title=?",
                (course_id, title)
            ).fetchone()
            if existing:
                title = f"{title} (导入于 {datetime.now().strftime('%m-%d %H:%M')})"
            
            cursor = db.execute(
                "INSERT INTO exams(course_id, title, description, exam_date, full_score, "
                "exam_pdf, answer_pdf, scope_candidates, scope_selected, parse_status) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    course_id,
                    title,
                    exam_info.get("description", ""),
                    exam_info.get("exam_date", ""),
                    exam_info.get("full_score", 100),
                    new_exam_pdf,
                    new_answer_pdf,
                    json.dumps(questions, ensure_ascii=False),
                    json.dumps([q.get("key") for q in questions if q.get("key")]),
                    exam_info.get("parse_status", "done") if questions else "",
                )
            )
            exam_id = cursor.lastrowid
            db.commit()
            
            return exam_id, None
            
    except zipfile.BadZipFile:
        return None, "无效的 ZIP 文件"
    except Exception as e:
        return None, f"导入失败：{e}"


def _update_image_refs(questions, mapping):
    """递归更新题目中的图片引用。"""
    for q in questions:
        for key in ("stem_images", "stem_image", "answer_images", "answer_image"):
            val = q.get(key)
            if not val:
                continue
            if isinstance(val, str):
                if val in mapping:
                    q[key] = mapping[val]
            elif isinstance(val, list):
                q[key] = [mapping.get(v, v) for v in val]
        
        subs = q.get("subquestions")
        if subs:
            _update_image_refs(subs, mapping)


def validate_exam_package(zip_data):
    """验证 ZIP 包是否有效。
    
    Returns:
        tuple: (is_valid, manifest_or_error)
    """
    try:
        if isinstance(zip_data, bytes):
            zip_data = io.BytesIO(zip_data)
        
        with zipfile.ZipFile(zip_data, 'r') as zf:
            manifest_data = zf.read("manifest.json")
            manifest = json.loads(manifest_data.decode('utf-8'))
            
            if not manifest.get("version"):
                return False, "缺少版本信息"
            if not manifest.get("exam"):
                return False, "缺少考试信息"
            
            return True, manifest
            
    except zipfile.BadZipFile:
        return False, "无效的 ZIP 文件"
    except KeyError:
        return False, "缺少 manifest.json"
    except json.JSONDecodeError as e:
        return False, f"manifest.json 格式错误: {e}"
    except Exception as e:
        return False, str(e)
