"""Batch-package budgets and pure preflight validation for system-bank ZIPs."""

import re
import zipfile
from contextlib import nullcontext
from dataclasses import dataclass

from utilities.system_bank_errors import PackageSafetyError
from utilities.system_bank_zip_safety import safe_member
from utilities.uploads import MAGIC_HEADS

BATCH_FORMAT = "gradelogy-exam-batch"
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}


@dataclass(frozen=True)
class ZipImportItem:
    source_path: str
    title: str
    status: str
    paper_id: int = None
    question_count: int = 0
    subject: str = ""
    year: object = ""
    exam_type: str = ""
    error_code: str = ""
    error: str = ""


@dataclass(frozen=True)
class ZipImportResult:
    mode: str
    items: tuple

    @property
    def total(self):
        return len(self.items)

    @property
    def imported(self):
        return sum(item.status == "imported" for item in self.items)

    @property
    def duplicates(self):
        return sum(item.status == "duplicate" for item in self.items)

    @property
    def failed(self):
        return sum(item.status == "failed" for item in self.items)

    @property
    def question_count(self):
        return sum(item.question_count for item in self.items if item.status == "imported")


@dataclass
class BatchBudget:
    limit: int
    declared: int = 0
    actual: int = 0
    members: int = 0
    mothers: int = 0
    parts: int = 0
    max_members: int = 4096
    max_mothers: int = 1000
    max_parts: int = 5000
    max_depth: int = 4

    def add_manifest(self, manifest):
        # Count malformed/business-invalid data too: it cannot bypass resource
        # limits or hide unsafe asset references behind later validation errors.
        raw = manifest.get("questions")
        if isinstance(raw, list):
            self.mothers += len(raw)
            stack = [(question, 1) for question in raw]
            while stack:
                question, depth = stack.pop()
                self.parts += 1
                if depth > self.max_depth or self.parts > self.max_parts:
                    raise PackageSafetyError("整批题目节点数量或层级超过限制")
                if isinstance(question, dict):
                    for field in ("stem_images", "answer_images", "stem_image", "answer_image"):
                        refs = question.get(field)
                        for ref in refs if isinstance(refs, list) else [refs]:
                            if isinstance(ref, str) and ref:
                                safe_member(ref)
                    children = question.get("subquestions")
                    if isinstance(children, list):
                        stack.extend((child, depth + 1) for child in children)
        if self.mothers > self.max_mothers:
            raise PackageSafetyError("整批母题数量超过限制")
        files = manifest.get("files")
        if isinstance(files, dict):
            for field in ("exam_pdf", "answer_pdf"):
                if isinstance(files.get(field), str) and files[field]:
                    safe_member(files[field])
        images = manifest.get("images")
        if isinstance(images, list):
            for ref in images:
                if isinstance(ref, str):
                    safe_member(ref)


def scan_archive(archive, members, budget, targets=None):
    budget.members += len(members)
    budget.declared += sum(info.file_size for info in members.values())
    if budget.members > budget.max_members or budget.declared > budget.limit:
        raise PackageSafetyError("整批 ZIP 文件数或解压总大小超过限制")
    for name, info in members.items():
        # Read even unreferenced payloads through EOF to verify CRC under the
        # same cumulative decompression limit; selected nested packages stage out.
        target_path = (targets or {}).get(name)
        context = open(target_path, "xb") if target_path else nullcontext(None)
        with context as target, archive.open(info) as source:
            size = 0
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                budget.actual += len(chunk)
                if budget.actual > budget.limit or size > info.file_size:
                    raise PackageSafetyError("整批 ZIP 实际解压大小超过限制")
                if target is not None:
                    target.write(chunk)
            if size != info.file_size:
                raise PackageSafetyError("ZIP 声明大小与实际内容不符")


def batch_entries(manifest, members, max_papers):
    if manifest.get("format") != BATCH_FORMAT or manifest.get("version") != "1.0":
        raise PackageSafetyError("仅支持 gradelogy-exam-batch 1.0 集合格式")
    entries = manifest.get("papers")
    if not isinstance(entries, list) or not 1 <= len(entries) <= max_papers:
        raise PackageSafetyError(f"集合 papers 必须包含 1～{max_papers} 卷")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise PackageSafetyError("集合 papers 每项必须是对象")
        path = safe_member(entry.get("path"))
        if path in seen or not path.lower().endswith(".zip") or path not in members or members[path].is_dir():
            raise PackageSafetyError("集合包含重复路径、缺失文件或非普通 ZIP 文件")
        seen.add(path)
        if "sha256" in entry and (not isinstance(entry["sha256"], str) or
                                  not re.fullmatch(r"[0-9a-fA-F]{64}", entry["sha256"])):
            raise PackageSafetyError("集合 sha256 必须是 64 位十六进制摘要")
        if "size_bytes" in entry and (type(entry["size_bytes"]) is not int or
                                      entry["size_bytes"] != members[path].file_size):
            raise PackageSafetyError("集合 size_bytes 与文件大小不符")
    return entries


def check_asset_types(archive, members, *, image_extensions=IMAGE_EXTENSIONS,
                      magic_heads=MAGIC_HEADS):
    for info in members.values():
        ext = info.filename.rsplit(".", 1)[-1].lower()
        if not info.is_dir() and ext in (*image_extensions, "pdf"):
            with archive.open(info) as stream:
                head = stream.read(16)
            if not any(head.startswith(sig) for sig in magic_heads[ext]) or \
                    (ext == "webp" and head[8:12] != b"WEBP"):
                raise PackageSafetyError(f"附件内容与文件类型不符：{info.filename}")


def validate_single_package(source, *, max_package_bytes, max_extract_bytes,
                            budget=None, copy_and_hash, members, scan,
                            parse_manifest, budget_factory, check_assets):
    """Validate a nested/single package without DB or AI side effects."""
    source.seek(0)
    digest = copy_and_hash(source, limit=max_package_bytes)
    source.seek(0)
    budget = budget or budget_factory(max_extract_bytes)
    with zipfile.ZipFile(source) as archive:
        member_map = members(archive, max_extract_bytes)
        scan(archive, member_map, budget)
        manifest = parse_manifest(archive, member_map)
        budget.add_manifest(manifest)
        check_assets(archive, member_map)
        return digest, manifest, member_map
