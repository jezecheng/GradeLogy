# -*- coding: utf-8 -*-
"""Versioned exam material packages with portable, non-billable AI provenance."""

import gzip
import hashlib
import io
import json
import logging
import math
import os
import secrets
import shutil
import stat
import zipfile
from pathlib import PurePosixPath

from . import ai_debug, ai_marks
from .exam_ai_history import (HISTORY_FORMAT, MAX_AI_PAYLOAD_BYTES, collect_exam_history,
                              json_bytes, normalize_history, resolve_history_payload)
from .time_utils import now_beijing


MANIFEST_VERSION = "1.1"
MAX_PACKAGE_BYTES = 512 * 1024 * 1024
MAX_PACKAGE_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_PACKAGE_FILE_BYTES = 128 * 1024 * 1024
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_PACKAGE_MEMBERS = 25000
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
_log = logging.getLogger("gradelogy.exam_package")


def _safe_member_name(name):
    if (not isinstance(name, str) or not name or "\\" in name or "\x00" in name
            or name.startswith("/") or ":" in name.split("/")[0]
            or ".." in name.split("/")):
        raise ValueError("考试包包含不安全的文件路径")
    return name


def _source_file(upload_dir, relative_path):
    _safe_member_name(relative_path)
    root = os.path.realpath(upload_dir)
    path = os.path.abspath(os.path.join(upload_dir, relative_path))
    if os.path.commonpath((root, os.path.realpath(path))) != root or os.path.islink(path):
        raise ValueError("考试附件路径超出上传目录")
    if not os.path.isfile(path):
        raise ValueError(f"考试附件缺失：{relative_path}")
    return path


def export_exam_package(exam, questions, upload_dir, db=None, teacher_id=None,
                        include_ai_payloads=False, output=None):
    """Return ZIP bytes; with output=file, write there and return the manifest.

    Only the exporting teacher's paper-processing calls and previously imported
    provenance are included. Student grading, credentials and local database IDs
    are not transferred as new local usage records.
    """
    exam = dict(exam)
    questions = json.loads(json_bytes(questions))  # Never change the live exam's image references.
    _validate_questions(questions)
    history, payload_sources = collect_exam_history(exam, db=db, teacher_id=teacher_id)
    history = normalize_history(history)
    image_files = set()
    _collect_images(questions, image_files)
    # Preserve distinct figures with the same basename, including legacy flat uploads.
    image_mapping = {path: f"{hashlib.sha256(path.encode()).hexdigest()[:16]}_{os.path.basename(path)}"
                     for path in sorted(image_files)}
    _update_image_refs(questions, image_mapping)
    buffer = output if output is not None else io.BytesIO()
    total_bytes = 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        def write_member(name, data=None, source=None):
            nonlocal total_bytes
            _safe_member_name(name)
            size = os.path.getsize(source) if source else len(data)
            total_bytes += size
            if size > MAX_PACKAGE_FILE_BYTES or total_bytes > MAX_PACKAGE_UNCOMPRESSED_BYTES:
                raise ValueError("考试包文件或解压后总体积超过限制；请取消原始 AI 载荷")
            if len(zf.infolist()) >= MAX_PACKAGE_MEMBERS:
                raise ValueError("考试包文件数量超过限制")
            if source:
                zf.write(source, name)
            else:
                zf.writestr(name, data)

        def write_payload(name, source_path):
            nonlocal total_bytes
            if len(zf.infolist()) >= MAX_PACKAGE_MEMBERS:
                raise ValueError("考试包文件数量超过限制")
            size, digest = 0, hashlib.sha256()
            try:
                with gzip.open(source_path, "rb") as source, zf.open(name, "w") as target:
                    while chunk := source.read(64 * 1024):
                        size += len(chunk)
                        total_bytes += len(chunk)
                        if size > min(MAX_AI_PAYLOAD_BYTES, MAX_PACKAGE_FILE_BYTES):
                            raise ValueError("单个 AI 原始载荷超过 128 MB 限制")
                        if total_bytes > MAX_PACKAGE_UNCOMPRESSED_BYTES:
                            raise ValueError("考试包解压后总体积超过限制；请取消原始 AI 载荷")
                        digest.update(chunk)
                        target.write(chunk)
            except (OSError, EOFError) as exc:
                # Never deliver a half-written raw payload as an apparently valid snapshot.
                raise ValueError("读取 AI 原始载荷失败；请修复文件或取消原始载荷") from exc
            return {"path": name, "size": size, "sha256": digest.hexdigest()}

        files = {"exam_pdf": None, "answer_pdf": None}
        pdf_members = {}
        for field, arcname in (("exam_pdf", "exam.pdf"), ("answer_pdf", "answer.pdf")):
            if exam.get(field):
                if exam[field] not in pdf_members:
                    write_member(arcname, source=_source_file(upload_dir, exam[field]))
                    pdf_members[exam[field]] = arcname
                files[field] = pdf_members[exam[field]]
        for old_path, new_name in image_mapping.items():
            if PurePosixPath(new_name).suffix.lower() not in _IMAGE_EXTENSIONS:
                raise ValueError("考试附图格式不支持")
            write_member(f"images/{new_name}", source=_source_file(upload_dir, old_path))

        payload_count = 0
        for operation_index, operation in enumerate(history["operations"]):
            for event_index, event in enumerate(operation["events"]):
                event["files"] = {}
                for kind in ("request", "response"):
                    source = payload_sources.get((operation_index, event_index, kind))
                    if not include_ai_payloads:
                        event["payload_status"][kind] = "omitted" if source else "not_recorded"
                        continue
                    if not source:
                        event["payload_status"][kind] = "not_recorded"
                        continue
                    if not source.get("allowed"):
                        event["payload_status"][kind] = "restricted"
                        continue
                    try:
                        source_path = resolve_history_payload(source)
                    except OSError:
                        event["payload_status"][kind] = "missing"
                        continue
                    extension = ".json" if source_path.endswith(".json.gz") else ".bin"
                    name = f"ai_payloads/operation_{operation_index}/event_{event_index}_{kind}{extension}"
                    event["files"][kind] = write_payload(name, source_path)
                    event["payload_status"][kind] = "included"
                    payload_count += 1
        history.update(payloads_included=bool(include_ai_payloads), payload_count=payload_count)
        history_bytes = json_bytes(history)
        if len(history_bytes) > MAX_JSON_BYTES:
            raise ValueError("AI 履历 JSON 超过 16 MB 限制")
        write_member("ai_history.json", data=history_bytes)
        manifest = {
            "version": MANIFEST_VERSION,
            "export_time": now_beijing().isoformat(),
            "exam": {
                "title": exam.get("title") or "",
                "description": exam.get("description") or "",
                "exam_date": exam.get("exam_date") or "",
                "full_score": exam.get("full_score") if exam.get("full_score") is not None else 100,
                "parse_status": exam.get("parse_status") or "",
                "ai_marks": ai_marks.normalize(exam.get("ai_marks")),
            },
            "files": files,
            "questions": questions,
            "images": sorted(image_mapping.values()),
            "ai_history": "ai_history.json",
            "ai_summary": history["summary"],
            "ai_payloads_included": bool(include_ai_payloads),
        }
        manifest_bytes = json_bytes(manifest)
        if len(manifest_bytes) > MAX_JSON_BYTES:
            raise ValueError("考试清单 JSON 超过 16 MB 限制")
        write_member("manifest.json", data=manifest_bytes)
    if buffer.tell() > MAX_PACKAGE_BYTES:
        raise ValueError("考试 ZIP 超过 512 MB 限制")
    if output is not None:
        return manifest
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


def import_exam_package(zip_data, upload_dir, course_id, db, teacher_id=None):
    """Import a snapshot atomically; return (exam_id, error), without new AI usage.

    A savepoint protects the caller's pending changes. Only this import's random
    attachment/payload directories are removed on failure; no existing files are
    overwritten. Imported raw payloads remain private to the importing teacher.
    """
    import_dir = namespace = None
    savepoint = False
    try:
        with zipfile.ZipFile(_package_stream(zip_data), "r") as zf:
            manifest, history, image_members = _load_package(zf)
            exam_info, files_info = manifest["exam"], manifest.get("files", {})
            questions = manifest.get("questions", [])
            title = exam_info.get("title", "导入的考试")
            if db.execute("SELECT id FROM exams WHERE course_id=? AND title=?", (course_id, title)).fetchone():
                title = f"{title} (导入于 {now_beijing().strftime('%m-%d %H:%M')})"
            if teacher_id is None:
                owner = db.execute("SELECT teacher_id FROM courses WHERE id=?", (course_id,)).fetchone()
                teacher_id = owner[0] if owner else None
            db.execute("SAVEPOINT exam_package_import")
            savepoint = True
            imported_marks = ai_marks.dump(ai_marks.normalize(exam_info.get("ai_marks")))
            cursor = db.execute(
                "INSERT INTO exams(course_id,title,description,exam_date,full_score,ai_marks) VALUES(?,?,?,?,?,?)",
                (course_id, title, exam_info.get("description", ""), exam_info.get("exam_date", ""),
                 exam_info.get("full_score", 100), imported_marks))
            exam_id = cursor.lastrowid
            relative_dir = f"course_{int(course_id)}/exams/exam_{exam_id}/import_{secrets.token_hex(8)}"
            target_dir = os.path.abspath(os.path.join(upload_dir, relative_dir))
            if os.path.commonpath((os.path.realpath(upload_dir), os.path.realpath(target_dir))) != os.path.realpath(upload_dir):
                raise ValueError("导入附件目录超出上传目录")
            os.makedirs(target_dir, exist_ok=False)
            import_dir = target_dir
            new_pdfs = {"exam_pdf": None, "answer_pdf": None}
            extracted_members = {}

            def extract_member(member, filename):
                if member in extracted_members:
                    return extracted_members[member]
                target = os.path.join(import_dir, filename)
                with zf.open(member) as source, open(target, "xb") as destination:
                    shutil.copyfileobj(source, destination, length=64 * 1024)
                extracted_members[member] = f"{relative_dir}/{filename}"
                return extracted_members[member]

            for field, filename in (("exam_pdf", "exam.pdf"), ("answer_pdf", "answer.pdf")):
                if files_info.get(field):
                    new_pdfs[field] = extract_member(files_info[field], filename)
            image_mapping = {}
            for index, (old_path, member) in enumerate(image_members.items()):
                filename = f"image_{index}{PurePosixPath(member).suffix.lower()}"
                image_mapping[old_path] = extract_member(member, filename)
            _update_image_refs(questions, image_mapping)

            if history["operations"]:
                saved_payloads = {}
                for operation_index, operation in enumerate(history["operations"]):
                    for event_index, event in enumerate(operation["events"]):
                        for kind, descriptor in event["files"].items():
                            if namespace is None:
                                namespace = ai_debug.new_exam_namespace(exam_id)
                            key = (descriptor["path"], descriptor["size"], descriptor["sha256"])
                            if key not in saved_payloads:
                                payload = _payload_data(zf, descriptor)
                                saved_payloads[key] = ai_debug.save_exam_payload(
                                    namespace, operation_index, event_index, kind, payload,
                                    extension=PurePosixPath(descriptor["path"]).suffix)
                            descriptor["stored_path"] = saved_payloads[key]
                history["_import"] = {"teacher_id": teacher_id, "namespace": namespace,
                                      "imported_at": now_beijing().isoformat()}
                history_json = json_bytes(history).decode("utf-8")
            else:
                history_json = ""
            db.execute(
                "UPDATE exams SET exam_pdf=?,answer_pdf=?,scope_candidates=?,scope_selected=?,"
                "parse_status=?,ai_history=? WHERE id=?",
                (new_pdfs["exam_pdf"], new_pdfs["answer_pdf"], json_bytes(questions).decode("utf-8"),
                 json.dumps([q.get("key") for q in questions if q.get("key")]),
                 "done" if questions else "", history_json, exam_id))
            db.execute("RELEASE SAVEPOINT exam_package_import")
            savepoint = False
            return exam_id, None
    except Exception as e:
        cleanup_errors = []
        if savepoint:
            try:
                db.execute("ROLLBACK TO SAVEPOINT exam_package_import")
                db.execute("RELEASE SAVEPOINT exam_package_import")
            except Exception as rollback_error:
                cleanup_errors.append(f"数据库回滚失败：{rollback_error}")
        if namespace:
            try:
                ai_debug.discard_exam_payloads(namespace)
            except OSError as cleanup_error:
                cleanup_errors.append(f"私有载荷清理失败：{cleanup_error}")
        if import_dir:
            try:
                shutil.rmtree(import_dir)
            except OSError as cleanup_error:
                cleanup_errors.append(f"附件清理失败：{cleanup_error}")
        _log.warning("考试包导入失败：%s", e)
        suffix = "；" + "；".join(cleanup_errors) if cleanup_errors else ""
        return None, f"导入失败：{e}{suffix}"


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


def _package_stream(data):
    if isinstance(data, bytes):
        if len(data) > MAX_PACKAGE_BYTES:
            raise ValueError("考试 ZIP 超过 512 MB 限制")
        return io.BytesIO(data)
    position = data.tell()
    data.seek(0, os.SEEK_END)
    size = data.tell()
    data.seek(position)
    if size > MAX_PACKAGE_BYTES:
        raise ValueError("考试 ZIP 超过 512 MB 限制")
    return data


def _read_json(bundle, name):
    if bundle.getinfo(name).file_size > MAX_JSON_BYTES:
        raise ValueError(f"{name} 超过 16 MB 限制")
    value = json.loads(bundle.read(name).decode("utf-8"))
    json_bytes(value)  # Also reject NaN and Infinity in otherwise valid JSON.
    return value


def _validate_questions(questions, depth=0, counter=None):
    if not isinstance(questions, list) or depth > 12:
        raise ValueError("题目结构格式无效或嵌套过深")
    counter = counter if counter is not None else [0]
    for question in questions:
        counter[0] += 1
        if not isinstance(question, dict) or counter[0] > 10000:
            raise ValueError("题目格式无效或题目数量超限")
        for field in ("stem_images", "stem_image", "answer_images", "answer_image"):
            images = question.get(field)
            if images:
                if isinstance(images, str):
                    images = [images]
                if not isinstance(images, list):
                    raise ValueError("题目附图引用无效")
                for path in images:
                    _safe_member_name(path)
        _validate_questions(question.get("subquestions") or [], depth + 1, counter)


def _payload_data(bundle, descriptor):
    member = bundle.getinfo(descriptor["path"])
    if member.file_size != descriptor["size"]:
        raise ValueError("AI 载荷大小与清单不一致")
    payload = bundle.read(member)
    if hashlib.sha256(payload).hexdigest() != descriptor["sha256"]:
        raise ValueError("AI 载荷 SHA-256 校验失败")
    return payload


def _load_package(bundle):
    members = bundle.infolist()
    if len(members) > MAX_PACKAGE_MEMBERS:
        raise ValueError("考试包文件数量超限")
    names, total_bytes = set(), 0
    for member in members:
        name = _safe_member_name(member.filename)
        if name in names:
            raise ValueError("考试包包含重复文件名")
        names.add(name)
        if stat.S_ISLNK(member.external_attr >> 16) or member.flag_bits & 1:
            raise ValueError("考试包不接受符号链接或加密文件")
        if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError("考试包压缩方式不支持")
        total_bytes += member.file_size
        if member.file_size > MAX_PACKAGE_FILE_BYTES or total_bytes > MAX_PACKAGE_UNCOMPRESSED_BYTES:
            raise ValueError("考试包单文件或解压后总体积超过限制")
    manifest = _read_json(bundle, "manifest.json")
    if not isinstance(manifest, dict) or manifest.get("version") not in ("1.0", "1.1"):
        raise ValueError("考试包版本无效，支持 1.0 / 1.1")
    exam = manifest.get("exam")
    if not isinstance(exam, dict) or not exam:
        raise ValueError("缺少考试信息")
    for field in ("title", "description", "exam_date"):
        if field in exam and not isinstance(exam[field], str):
            raise ValueError(f"考试 {field} 格式无效")
    score = exam.get("full_score", 100)
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score) or score < 0:
        raise ValueError("考试满分必须是有限非负数")
    questions = manifest.get("questions", [])
    _validate_questions(questions)
    files = manifest.get("files", {})
    if not isinstance(files, dict):
        raise ValueError("考试 PDF 清单无效")
    for field in ("exam_pdf", "answer_pdf"):
        name = files.get(field)
        if name:
            _safe_member_name(name)
            if name not in names or PurePosixPath(name).suffix.lower() != ".pdf":
                raise ValueError("考试 PDF 文件缺失或格式无效")
    images = manifest.get("images", [])
    if not isinstance(images, list) or len(images) != len(set(images)):
        raise ValueError("考试附图清单无效或重复")
    image_members = {}
    for path in images:
        _safe_member_name(path)
        member = f"images/{PurePosixPath(path).name}"
        if member not in names or PurePosixPath(member).suffix.lower() not in _IMAGE_EXTENSIONS:
            raise ValueError("考试附图缺失或格式无效")
        if member in image_members.values():
            raise ValueError("考试附图存在同名冲突，请重新导出")
        image_members[path] = member
    references = set()
    _collect_images(questions, references)
    if references - set(image_members):
        raise ValueError("题目附图未在考试包中声明")
    history_file = manifest.get("ai_history")
    if history_file:
        if history_file != "ai_history.json":
            raise ValueError("AI 履历清单文件名无效")
        history = normalize_history(_read_json(bundle, history_file))
    else:
        history = normalize_history({"format": HISTORY_FORMAT, "operations": []})
    if len(json_bytes(history)) > MAX_JSON_BYTES:
        raise ValueError("标准化后的 AI 履历超过 16 MB 限制")
    checked = set()
    for operation in history["operations"]:
        for event in operation["events"]:
            for descriptor in event["files"].values():
                key = (descriptor["path"], descriptor["size"], descriptor["sha256"])
                if key not in checked:
                    _payload_data(bundle, descriptor)
                    checked.add(key)
    manifest["ai_summary"] = history["summary"]
    return manifest, history, image_members


def validate_exam_package(zip_data):
    """Validate legacy/new metadata, bounded ZIP members and payload integrity."""
    try:
        with zipfile.ZipFile(_package_stream(zip_data), "r") as bundle:
            manifest, _, _ = _load_package(bundle)
            return True, manifest
    except Exception as exc:
        return False, str(exc)
