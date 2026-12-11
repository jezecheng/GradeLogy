"""Single/batch ZIP dispatch and all-or-nothing preflight orchestration."""

import io
import logging
import os
import sqlite3
import tempfile
import zipfile
import zlib

from utilities.system_bank_errors import PackageError, PackageSafetyError

log = logging.getLogger("gradelogy.system")


def import_zip_package(db, upload_dir, package, *, package_name, imported_by,
                       metadata=None, override_batch_metadata=False,
                       max_package_bytes, max_extract_bytes, max_batch_papers,
                       batch_only=False, services):
    """Dispatch a single ZIP or preflight a collection before per-paper commits."""
    if db.in_transaction:
        raise RuntimeError("系统题库导入前必须先提交已有事务")
    services["require_editor"](db, imported_by)
    if not isinstance(package_name, str) or not package_name.lower().endswith(".zip"):
        raise PackageError("系统题库只允许从 ZIP 试卷包导入")
    package_name = services["text"](
        package_name.replace("\\", "/").rsplit("/", 1)[-1],
        "ZIP 文件名", required=True, limit=200)
    if any(ord(char) < 32 or ord(char) == 127 for char in package_name):
        raise PackageSafetyError("ZIP 文件名不能包含控制字符")
    source = io.BytesIO(package) if isinstance(package, bytes) else package
    source.seek(0)
    services["copy_and_hash"](source, limit=max_package_bytes)
    source.seek(0)
    try:
        with zipfile.ZipFile(source) as outer:
            members = services["members"](outer, max_extract_bytes)
            manifest = services["manifest"](outer, members, identify=True)
            if "format" not in manifest and not batch_only:
                result = services["import_single"](
                    db, upload_dir, source, package_name=package_name,
                    imported_by=imported_by, metadata=metadata,
                    max_package_bytes=max_package_bytes,
                    max_extract_bytes=max_extract_bytes)
                paper = services["get_paper"](db, result.paper_id)
                item = services["item_type"](
                    package_name, paper["title"],
                    "duplicate" if result.duplicate else "imported",
                    result.paper_id, result.question_count,
                    paper["subject"], paper["year"], paper["exam_type"])
                return services["result_type"]("single", (item,))

            entries = services["batch_entries"](manifest, members, max_batch_papers)
            budget = services["budget_factory"](max_extract_bytes)
            root = os.path.join(upload_dir, "system_bank")
            os.makedirs(root, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".import_batch_", dir=root) as staging:
                targets = {entry["path"]: os.path.join(staging, f"{i}.zip")
                           for i, entry in enumerate(entries)}
                services["scan_archive"](outer, members, budget, targets)
                plans = []
                for entry in entries:
                    with open(targets[entry["path"]], "rb") as inner:
                        digest, child, child_members = services["validate_single"](
                            inner, max_package_bytes=max_package_bytes,
                            max_extract_bytes=max_extract_bytes, budget=budget)
                    if "sha256" in entry and digest != entry["sha256"].lower():
                        raise PackageSafetyError("集合 sha256 与内层 ZIP 内容不符")
                    prepared, error = None, ""
                    overrides = metadata if override_batch_metadata else {}
                    try:
                        prepared = services["prepare_package"](child, child_members, overrides)
                    except PackageSafetyError:
                        raise
                    except PackageError as exc:
                        error = str(exc)
                    exam = child.get("exam") if isinstance(child.get("exam"), dict) else {}
                    title = (exam.get("title", "")[:200]
                             if isinstance(exam.get("title"), str) else entry["path"])
                    classification = {}
                    try:
                        classification = services["metadata"](exam, overrides)
                    except PackageError:
                        pass
                    plans.append((entry, digest, prepared, title, error, classification))

                items = []
                for entry, digest, prepared, title, error, classification in plans:
                    if error:
                        items.append(services["item_type"](
                            entry["path"], title, "failed", error_code="invalid_paper",
                            error=error, subject=classification.get("subject", ""),
                            year=classification.get("year", ""),
                            exam_type=classification.get("exam_type", "")))
                        continue
                    exam = prepared[0]
                    try:
                        with open(targets[entry["path"]], "rb") as inner, zipfile.ZipFile(inner) as archive:
                            result = services["store_package"](
                                db, upload_dir, archive, prepared,
                                entry["path"].rsplit("/", 1)[-1], digest,
                                imported_by, max_extract_bytes)
                    except (OSError, sqlite3.Error):
                        log.exception("系统题库集合单卷提交失败 user=%s path=%s",
                                      imported_by, entry["path"])
                        items.append(services["item_type"](
                            entry["path"], title, "failed", subject=exam["subject"],
                            year=exam["year"], exam_type=exam["exam_type"],
                            error_code="storage_error",
                            error="该卷提交失败，未收录；请检查存储空间或稍后重试"))
                    else:
                        paper = services["get_paper"](db, result.paper_id)
                        items.append(services["item_type"](
                            entry["path"], paper["title"],
                            "duplicate" if result.duplicate else "imported",
                            result.paper_id, result.question_count,
                            paper["subject"], paper["year"], paper["exam_type"]))
                return services["result_type"]("batch", tuple(items))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError,
            NotImplementedError, zlib.error):
        raise PackageSafetyError("无效或损坏的 ZIP 文件，请重新导出试卷包") from None
