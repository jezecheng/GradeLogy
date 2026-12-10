# -*- coding: utf-8 -*-
"""系统题库：安全 ZIP 导入、母题索引与共享试题服务。

不依赖课程；ZIP 离线导入，PDF/AI 工作流另见 system_bank_workflow。保留母题 ID。
教师/管理员维护路由与学生检索/收录路由分离；个人收录由调用方提交事务。
"""
import hashlib
import io
import json
import logging
import math
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
import zipfile
import zlib
from contextlib import nullcontext
from dataclasses import dataclass

import config as cfg
from utilities import ai_marks
from utilities.uploads import MAGIC_HEADS
from utilities.exam_analysis import confidence

MANIFEST_VERSIONS = {"1.0", "1.1"}
MAX_MANIFEST_BYTES = 5 * 1024 * 1024
MAX_MEMBERS = 4096
MAX_MOTHERS = 1000
MAX_PARTS = 5000
MAX_DEPTH = 4
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
SUBJECTS = ("数学", "语文", "英语", "物理", "化学", "生物", "历史", "地理",
            "道德与法治", "科学", "思想政治", "跨学科")
EXAM_TYPES = ("高考", "中考", "模拟考试", "期中考试", "期末考试", "月考", "学业水平考试", "竞赛")
PAPER_EDIT_FIELDS = ("title", "subject", "year", "exam_type", "description", "exam_date", "full_score")
QUESTION_EDIT_FIELDS = ("source_no", "stem", "answer", "solution", "method", "hint", "tags", "difficulty", "needs_image")
IMAGE_FIELDS = ("stem_images", "answer_images")
MAX_EDIT_IMAGES = 20
MAX_EDIT_IMAGE_BYTES = 5 * 1024 * 1024
BUSY_WORKFLOW_STATES = {"parse_queued", "parsing", "generation_queued", "generating",
                        "complement_queued", "complementing", "tagify_queued", "tagifying"}
COMPLETENESS_CHECKS = (
    ("answer", lambda p: isinstance(p.get("answer"), str) and bool(p["answer"].strip()), "答案"),
    ("solution", lambda p: isinstance(p.get("solution"), str) and bool(p["solution"].strip()), "解析"),
    ("tags", lambda p: bool(tag_names(p.get("tags"))), "知识点标签"),
    ("method_tags", lambda p: bool(tag_names(p.get("method_tags"))), "方法论标签"),
    ("difficulty", lambda p: type(p.get("difficulty")) in (int, float) and
     math.isfinite(p["difficulty"]) and 1 <= p["difficulty"] <= 5, "难度评级"),
)
log = logging.getLogger("gradelogy.system")


class PackageError(ValueError):
    """可直接显示给导入者的格式/安全错误。"""


class PackageSafetyError(PackageError):
    """必须在整批写入前拒绝的安全/容器错误。"""

    code = "unsafe_package"


class EditConflict(ValueError):
    """编辑版本已过期，不能静默覆盖其他教师的修改。"""


def _require_editor(db, user_id):
    if not db.execute("SELECT 1 FROM users WHERE id=? AND active=1 AND role IN ('admin','teacher')",
                      (user_id,)).fetchone():
        raise PackageError("只有启用的管理员或教师可以维护系统题库")


@dataclass(frozen=True)
class ImportResult:
    paper_id: int
    question_count: int
    duplicate: bool = False


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _text(value, label, *, required=False, limit=10000):
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise PackageError(f"{label}必须是长度不超过 {limit} 的文字")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise PackageError(f"{label}包含无效的文字编码") from None
    value = value.strip()
    if required and not value:
        raise PackageError(f"缺少{label}")
    return value


def _number(value, label, low, high, *, missing=None):
    if value is None or value == "":
        return missing
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise PackageError(f"{label}必须是 {low}～{high} 的数字")
    try:
        number = float(value)
    except (ValueError, OverflowError):
        raise PackageError(f"{label}必须是 {low}～{high} 的数字") from None
    if not math.isfinite(number) or not low <= number <= high:
        raise PackageError(f"{label}必须是 {low}～{high} 的数字")
    return int(number) if number.is_integer() else number


def _key(value, fallback, label):
    if value is None or value == "":
        return fallback
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    return _text(value, label, required=True, limit=120)


def _safe_member(name):
    if not isinstance(name, str) or not name or len(name) > 512 or \
            any(c in name for c in ("\\", ":")) or name.startswith("/") or \
            any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise PackageSafetyError("ZIP 包含不安全的文件路径")
    if any(part in ("", ".", "..") for part in name.rstrip("/").split("/")):
        raise PackageSafetyError("ZIP 包含不安全的文件路径")
    return name


def _members(archive, max_extract_bytes):
    infos = archive.infolist()
    if len(infos) > MAX_MEMBERS:
        raise PackageSafetyError(f"ZIP 文件数不能超过 {MAX_MEMBERS}")
    members, total = {}, 0
    for info in infos:
        # orig_filename 保留 NUL 截断前的名字；不能只检查 filename。
        _safe_member(info.orig_filename)
        name = info.filename
        if name in members:
            raise PackageSafetyError("ZIP 包含重复的文件路径")
        mode = stat.S_IFMT(info.external_attr >> 16)
        if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise PackageSafetyError("ZIP 不能包含符号链接或特殊文件")
        if mode == stat.S_IFDIR and not info.is_dir():
            raise PackageSafetyError("ZIP 目录不能伪装成普通文件")
        if info.flag_bits & 1:
            raise PackageSafetyError("不支持加密 ZIP，请先解密后导入")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise PackageSafetyError("不支持此 ZIP 压缩方式")
        total += info.file_size
        if total > max_extract_bytes:
            raise PackageSafetyError("ZIP 解压后的总大小超过限制")
        if info.file_size > 1024 * 1024 and info.file_size > max(1, info.compress_size) * 1000:
            raise PackageSafetyError("ZIP 文件解压比例异常")
        members[name] = info
    return members


def _unique_json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PackageSafetyError("manifest.json 包含重复字段")
        result[key] = value
    return result


def _invalid_json_constant(_):
    raise PackageSafetyError("manifest.json 不能包含 NaN 或 Infinity")


def _json_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise PackageSafetyError("manifest.json 的数字必须是有限值")
    return number


def _manifest(archive, members, *, identify=False):
    member = members.get("manifest.json")
    if member is None or member.is_dir():
        raise PackageSafetyError("ZIP 根目录缺少 manifest.json；普通总 ZIP 不能导入，请制作带集合清单的包")
    if member.file_size > MAX_MANIFEST_BYTES:
        raise PackageSafetyError("manifest.json 超过 5MB 限制")
    try:
        value = json.loads(archive.read(member).decode("utf-8-sig"),
                           object_pairs_hook=_unique_json_pairs,
                           parse_constant=_invalid_json_constant, parse_float=_json_float)
        _json(value).encode("utf-8")  # 拒绝 JSON 转义里的孤立代理字符。
    except PackageError:
        raise
    except (UnicodeError, ValueError, RecursionError):
        raise PackageSafetyError("manifest.json 必须是有效的 UTF-8 JSON") from None
    if identify:
        if not isinstance(value, dict):
            raise PackageSafetyError("manifest.json 必须是对象")
        return value
    _single_manifest(value)
    return value


def _single_manifest(value):
    if isinstance(value, dict) and "format" in value:
        raise PackageSafetyError("单卷包不能声明集合或未知 format；不支持嵌套集合")
    if not isinstance(value, dict) or not isinstance(value.get("version"), str) or value["version"] not in MANIFEST_VERSIONS:
        raise PackageSafetyError("仅支持 GradeLogy 1.0 / 1.1 试卷 ZIP 包")


def _metadata(exam, overrides):
    if not isinstance(exam, dict):
        raise PackageError("manifest.json 缺少 exam 试卷信息")
    date = _text(exam.get("exam_date"), "考试日期", limit=40)
    year = overrides.get("year") or exam.get("year")
    if not year and re.match(r"^\d{4}-", date):
        year = date[:4]
    year = _number(year, "年份", 1900, 2100)
    if year is None or not isinstance(year, int):
        raise PackageError("请在包内或导入表单填写四位年份（1900～2100）")
    return {
        "title": _text(exam.get("title"), "试卷标题", required=True, limit=200),
        "subject": _text(overrides.get("subject") or exam.get("subject"),
                         "科目（可在导入表单补充）", required=True, limit=40),
        "year": year,
        "exam_type": _text(overrides.get("exam_type") or exam.get("exam_type"),
                           "考试性质（可在导入表单补充）", required=True, limit=40),
        "description": _text(exam.get("description"), "试卷说明"),
        "exam_date": date,
        "full_score": _number(exam.get("full_score"), "满分", 0, 100000, missing=100),
        "ai_marks": ai_marks.normalize(exam.get("ai_marks")),
    }


def _tags(raw):
    if raw is None or raw == "":
        return []
    values = [raw] if isinstance(raw, str) else raw
    if not isinstance(values, list) or len(values) > 50:
        raise PackageError("每个母题/小问的知识点标签必须是最多 50 项的列表")
    result, seen = [], set()
    for value in values:
        category = ""
        if isinstance(value, dict):
            category = _text(value.get("category"), "知识点分类", limit=80)
            value = value.get("tag") or value.get("name")
        tag = _text(value, "知识点标签", required=True, limit=120)
        if tag and tag not in seen:
            seen.add(tag)
            result.append((tag, category))
    return result


def _read_tag_entries(raw):
    """兼容已存储的文字/对象标签；读取时忽略坏项，不改库或放宽导入校验。"""
    values = [raw] if isinstance(raw, (str, dict)) else raw if isinstance(raw, (list, tuple)) else []
    result, seen = [], set()
    for value in values:
        category = ""
        if isinstance(value, dict):
            category = value.get("category")
            value = value.get("tag") or value.get("name")
        try:
            tag = _text(value, "知识点标签", required=True, limit=120)
        except PackageError:
            continue
        try:
            category = _text(category, "知识点分类", limit=80)
        except PackageError:
            category = ""
        if tag not in seen:
            seen.add(tag)
            result.append((tag, category))
    return result


def tag_names(raw):
    """给展示、编辑表单、相似题和助手提供稳定去重的标签文字列表。"""
    return [tag for tag, _ in _read_tag_entries(raw)]


def walk_parts(question):
    """母题与小问顺序遍历；只用于经过导入校验的结构。"""
    yield question
    for part in question.get("subquestions") or []:
        yield from walk_parts(part)


def apply_completeness(part):
    """逐级计算完整性：叶子五项齐全，父题所有子题齐全；缺失项去重。"""
    children = part.get("subquestions") or []
    if children:
        for child in children:
            apply_completeness(child)
        issues = list(dict.fromkeys(issue for child in children for issue in child["completeness_issues"]))
    else:
        issues = [label for _, check, label in COMPLETENESS_CHECKS if not check(part)]
    part["completeness_issues"] = issues
    part["is_complete"] = not issues
    return part["is_complete"]


def _decorate_question_metadata(question, root_marks=None):
    """只读视图：保留直接标记，父题 AI/知识点标签为自身与子题并集。"""
    def decorate(part, extra_marks=None):
        children = part.get("subquestions") or []
        for child in children:
            decorate(child)
        provenance = []
        for field, source in (("generation_model", "generate"), ("tagified_by", "tagify")):
            model = part.get(field)
            if isinstance(model, str) and model.strip():
                provenance.append(ai_marks.make_mark(model=model, source=source, at="来源记录未注明时间"))
        part["own_ai_marks"] = ai_marks.union(extra_marks, part.get("ai_marks"), provenance)
        part["ai_marks"] = ai_marks.union(part["own_ai_marks"], *[child["ai_marks"] for child in children])
        part["aggregate_tags"] = list(dict.fromkeys([
            *tag_names(part.get("tags")), *[tag for child in children for tag in child["aggregate_tags"]]]))
    decorate(question, root_marks)
    apply_completeness(question)
    return question


def _paper_metadata(db, papers):
    """一次读取当前页试卷的全部母题；汇总不受母题分页影响，也不写回库。"""
    if not papers:
        return
    by_id = {paper["id"]: paper for paper in papers}
    questions = {pid: [] for pid in by_id}
    placeholders = ",".join("?" for _ in by_id)
    for row in db.execute(f"SELECT paper_id,question_json,ai_marks FROM system_bank_questions "
                          f"WHERE paper_id IN ({placeholders}) ORDER BY paper_id,ordinal", list(by_id)):
        data = _decorate_question_metadata(json.loads(row["question_json"]), row["ai_marks"])
        questions[row["paper_id"]].append(data)
    for pid, paper in by_id.items():
        mothers = questions[pid]
        paper["own_ai_marks"] = ai_marks.normalize(paper.get("ai_marks"))
        paper["ai_marks"] = ai_marks.union(paper["own_ai_marks"], *[q["ai_marks"] for q in mothers])
        paper["inherited_ai_marks"] = ai_marks.difference(paper["ai_marks"], paper["own_ai_marks"])
        paper["tags"] = sorted({tag for q in mothers for tag in q["aggregate_tags"]})
        paper["completeness_issues"] = list(dict.fromkeys(issue for q in mothers for issue in q["completeness_issues"]))
        paper["is_complete"] = bool(mothers) and all(q["is_complete"] for q in mothers)
        paper["complete_questions"] = sum(q["is_complete"] for q in mothers)


def _questions(raw):
    if not isinstance(raw, list) or not raw or len(raw) > MAX_MOTHERS:
        raise PackageError(f"questions 必须包含 1～{MAX_MOTHERS} 道母题")
    seen, count, result = set(), 0, []

    def normalise(value, default_key, default_no, depth, tag_rows):
        nonlocal count
        count += 1
        if not isinstance(value, dict) or depth > MAX_DEPTH or count > MAX_PARTS:
            raise PackageError("题目结构无效、小问层级过深或数量超过限制")
        q = dict(value)
        q["key"] = _key(q.get("key"), default_key, "题目 key")
        if q["key"] in seen:
            raise PackageError(f"试卷内题目 key 重复：{q['key']}")
        seen.add(q["key"])
        q["no"] = _key(q.get("no") or q.get("source_no"), default_no, "题号")
        q["source_no"] = _key(q.get("source_no"), q["no"], "原卷题号")
        for field, label in (("stem", "题干"), ("answer", "答案"), ("solution", "解析"),
                             ("method", "解题方法"), ("hint", "题目提示")):
            q[field] = _text(q.get(field), label, limit=50000)
        # 旧包以 0 表示未评估；未知难度不猜成基础题。
        difficulty = q.get("difficulty")
        q["difficulty"] = (None if difficulty in (None, "", 0, "0") and not isinstance(difficulty, bool)
                           else _number(difficulty, "题目难度", 1, 5))
        tags = _tags(q.get("tags"))
        q["tags"] = [tag for tag, _ in tags]
        tag_rows.extend((q["key"], tag, category) for tag, category in tags)
        for kind in ("stem", "answer"):
            images = []
            for field in (f"{kind}_images", f"{kind}_image"):
                refs = q.get(field)
                refs = [] if refs is None or refs == "" else refs
                refs = [refs] if isinstance(refs, str) else refs
                if not isinstance(refs, list) or len(refs) > 100:
                    raise PackageError("题目附图必须是路径文字或路径列表")
                for ref in refs:
                    _safe_member(ref)
                    if ref not in images:
                        images.append(ref)
            q[f"{kind}_images"] = images
            q.pop(f"{kind}_image", None)
        children = q.get("subquestions")
        children = [] if children is None else children
        if not isinstance(children, list):
            raise PackageError("subquestions 必须是小问列表")
        q["subquestions"] = [normalise(part, f"{q['key']}.{i}", f"{q['no']}.{i}", depth + 1, tag_rows)
                             for i, part in enumerate(children, 1)]
        if not children and not q["stem"] and not q["stem_images"]:
            raise PackageError(f"题目 {q['no']} 缺少题干或题干附图")
        return q

    for ordinal, value in enumerate(raw, 1):
        tag_rows = []
        q = normalise(value, f"q{ordinal - 1}", str(ordinal), 1, tag_rows)
        difficulty, source = q["difficulty"], "package"
        if difficulty is None:
            child_values = [part["difficulty"] for part in list(walk_parts(q))[1:]
                            if part["difficulty"] is not None]
            difficulty = max(child_values) if child_values else None
            source = "subquestions" if child_values else "unknown"
        result.append({"data": q, "ordinal": ordinal, "tag_rows": tag_rows,
                       "difficulty": difficulty, "difficulty_source": source,
                       "search_text": "\n".join(part["stem"] + "\n" + part["hint"] + "\n" +
                                                 " ".join(part["tags"]) for part in walk_parts(q))})
    return result


def _assets(manifest, questions, members):
    files = manifest.get("files")
    files = {} if files is None else files
    images = manifest.get("images")
    images = [] if images is None else images
    if not isinstance(files, dict) or not isinstance(images, list):
        raise PackageError("files / images 格式无效")
    assets, image_refs = [], set()
    pdfs = {"exam_pdf": "", "answer_pdf": ""}
    for field in pdfs:
        ref = files.get(field)
        if not ref:
            continue
        _safe_member(ref)
        if ref not in members or members[ref].is_dir():
            raise PackageError(f"ZIP 缺少已声明的 PDF：{ref}")
        if not ref.lower().endswith(".pdf"):
            raise PackageError("试卷/答案附件必须是 PDF")
        name = "exam.pdf" if field == "exam_pdf" else "answer.pdf"
        pdfs[field] = name
        assets.append({"name": name, "member": ref, "kind": field})
    for ref in images:
        image_refs.add(_safe_member(ref))
    for mother in questions:
        for part in walk_parts(mother["data"]):
            image_refs.update(part["stem_images"] + part["answer_images"])
    mapping, source_names = {}, {}
    for ref in sorted(image_refs):
        _safe_member(ref)
        member = ref if ref in members else f"images/{ref.rsplit('/', 1)[-1]}"
        if member not in members or members[member].is_dir():
            raise PackageError(f"ZIP 缺少题目附图：{ref}")
        ext = member.rsplit(".", 1)[-1].lower()
        if ext not in IMAGE_EXTENSIONS:
            raise PackageError("题目附图只支持 PNG / JPEG / WebP")
        if member not in source_names:
            name = f"image_{len(source_names) + 1:04d}.{ext}"
            source_names[member] = name
            assets.append({"name": name, "member": member, "kind": "image"})
        mapping[ref] = source_names[member]
    for mother in questions:
        for part in walk_parts(mother["data"]):
            for field in ("stem_images", "answer_images"):
                part[field] = [mapping[ref] for ref in part[field]]
    return assets, pdfs


def _copy_and_hash(source, target=None, *, limit):
    digest, size = hashlib.sha256(), 0
    while chunk := source.read(1024 * 1024):
        size += len(chunk)
        if size > limit:
            raise PackageSafetyError("ZIP 或解压文件大小超过限制")
        digest.update(chunk)
        if target is not None:
            target.write(chunk)
    return digest.hexdigest()


def _copy_asset(archive, asset, directory, max_extract_bytes):
    ext = asset["name"].rsplit(".", 1)[-1]
    with archive.open(asset["member"]) as source:
        head = source.read(16)
        if not any(head.startswith(sig) for sig in MAGIC_HEADS[ext]) or \
                (ext == "webp" and head[8:12] != b"WEBP"):
            raise PackageError(f"附件内容与文件类型不符：{asset['member']}")
    with archive.open(asset["member"]) as source, open(os.path.join(directory, asset["name"]), "xb") as target:
        return _copy_and_hash(source, target, limit=max_extract_bytes)


def _content_hash(exam, questions, hashes):
    # 题目附图按内容识别，不因 ZIP 重打包或图片改名/排序而产生重复母题。
    canonical = json.loads(_json(questions))
    for mother in canonical:
        for part in walk_parts(mother["data"]):
            for field in ("stem_images", "answer_images"):
                part[field] = [hashes[name] for name in part[field]]
    material = {"exam": exam, "questions": canonical,
                "pdfs": {name: hashes[name] for name in ("exam.pdf", "answer.pdf") if name in hashes},
                "images": sorted({value for name, value in hashes.items() if name.startswith("image_")})}
    return hashlib.sha256(_json(material).encode()).hexdigest()


def _prepare_package(manifest, members, metadata):
    questions = _questions(manifest.get("questions"))
    assets, pdfs = _assets(manifest, questions, members)
    exam = _metadata(manifest.get("exam"), metadata or {})
    return exam, questions, assets, pdfs


def _store_package(db, upload_dir, archive, prepared, package_name,
                   package_hash, imported_by, max_extract_bytes):
    exam, questions, assets, pdfs = prepared
    existing = db.execute("SELECT id,question_count FROM system_bank_papers WHERE package_sha256=?",
                          (package_hash,)).fetchone()
    if existing:
        return ImportResult(existing[0], existing[1], True)
    root = os.path.join(upload_dir, "system_bank")
    os.makedirs(root, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".import_", dir=root) as staging:
        hashes = {asset["name"]: _copy_asset(archive, asset, staging, max_extract_bytes) for asset in assets}
        for asset in assets:
            asset["sha256"] = hashes[asset["name"]]
        content_hash = _content_hash(exam, questions, hashes)
        return _save_import(db, root, staging, exam, questions, assets, pdfs,
                            package_name, package_hash, content_hash, imported_by)


def import_package(db, upload_dir, package, *, package_name, imported_by, metadata=None,
                   max_package_bytes=None, max_extract_bytes=None):
    """导入一张试卷，失败清理本次文件和事务；重复包返回原有稳定 ID。

    不提交/回滚调用方已有事务：有未提交写入时拒绝开始导入。分类表单可补充或
    覆盖 ZIP 分类；完全相同 ZIP 无论分类如何填写，都不会重复收录或覆盖旧分类。
    """
    if db.in_transaction:
        raise RuntimeError("系统题库导入前必须先提交已有事务")
    _require_editor(db, imported_by)
    if not isinstance(package_name, str) or not package_name.lower().endswith(".zip"):
        raise PackageError("系统题库只允许从 ZIP 试卷包导入")
    package_name = _text(package_name.replace("\\", "/").rsplit("/", 1)[-1], "ZIP 文件名", required=True, limit=200)
    if any(ord(char) < 32 or ord(char) == 127 for char in package_name):
        raise PackageError("ZIP 文件名不能包含控制字符")
    max_package_bytes = (cfg.get("SYSTEM_BANK_MAX_UPLOAD_MB") * 1024 * 1024
                         if max_package_bytes is None else max_package_bytes)
    max_extract_bytes = (cfg.get("SYSTEM_BANK_MAX_EXTRACT_MB") * 1024 * 1024
                         if max_extract_bytes is None else max_extract_bytes)
    source = io.BytesIO(package) if isinstance(package, bytes) else package
    source.seek(0)
    package_hash = _copy_and_hash(source, limit=max_package_bytes)
    source.seek(0)
    try:
        with zipfile.ZipFile(source) as archive:
            members = _members(archive, max_extract_bytes)
            manifest = _manifest(archive, members)
            _scan_archive(archive, members, _BatchBudget(max_extract_bytes))
            prepared = _prepare_package(manifest, members, metadata)
            return _store_package(db, upload_dir, archive, prepared, package_name,
                                  package_hash, imported_by, max_extract_bytes)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, NotImplementedError, zlib.error):
        raise PackageError("无效或损坏的 ZIP 文件，请重新导出试卷包") from None


BATCH_FORMAT = "gradelogy-exam-batch"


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
class _BatchBudget:
    limit: int
    declared: int = 0
    actual: int = 0
    members: int = 0
    mothers: int = 0
    parts: int = 0

    def add_manifest(self, manifest):
        # 原始结构也计数，业务坏卷不能绕过资源预算或隐藏危险引用。
        raw = manifest.get("questions")
        if isinstance(raw, list):
            self.mothers += len(raw)
            stack = [(q, 1) for q in raw]
            while stack:
                q, depth = stack.pop()
                self.parts += 1
                if depth > MAX_DEPTH or self.parts > MAX_PARTS:
                    raise PackageSafetyError("整批题目节点数量或层级超过限制")
                if isinstance(q, dict):
                    for field in ("stem_images", "answer_images", "stem_image", "answer_image"):
                        refs = q.get(field)
                        for ref in refs if isinstance(refs, list) else [refs]:
                            if isinstance(ref, str) and ref:
                                _safe_member(ref)
                    children = q.get("subquestions")
                    if isinstance(children, list):
                        stack.extend((child, depth + 1) for child in children)
        if self.mothers > MAX_MOTHERS:
            raise PackageSafetyError("整批母题数量超过限制")
        files = manifest.get("files")
        if isinstance(files, dict):
            for field in ("exam_pdf", "answer_pdf"):
                if isinstance(files.get(field), str) and files[field]:
                    _safe_member(files[field])
        images = manifest.get("images")
        if isinstance(images, list):
            for ref in images:
                if isinstance(ref, str):
                    _safe_member(ref)


def _scan_archive(archive, members, budget, targets=None):
    budget.members += len(members)
    budget.declared += sum(info.file_size for info in members.values())
    if budget.members > MAX_MEMBERS or budget.declared > budget.limit:
        raise PackageSafetyError("整批 ZIP 文件数或解压总大小超过限制")
    for name, info in members.items():
        # 包括未引用资料：读至 EOF 验证 CRC，实际流大小同样受共同预算限制。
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


def _batch_entries(manifest, members, max_papers):
    if manifest.get("format") != BATCH_FORMAT or manifest.get("version") != "1.0":
        raise PackageSafetyError("仅支持 gradelogy-exam-batch 1.0 集合格式")
    entries = manifest.get("papers")
    if not isinstance(entries, list) or not 1 <= len(entries) <= max_papers:
        raise PackageSafetyError(f"集合 papers 必须包含 1～{max_papers} 卷")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise PackageSafetyError("集合 papers 每项必须是对象")
        path = _safe_member(entry.get("path"))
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


def validate_single_package(source, *, max_package_bytes, max_extract_bytes, budget=None):
    """无数据库、无 AI 的共享预检接口；供集合导入与离线打包复用。"""
    source.seek(0)
    digest = _copy_and_hash(source, limit=max_package_bytes)
    source.seek(0)
    budget = budget or _BatchBudget(max_extract_bytes)
    with zipfile.ZipFile(source) as archive:
        members = _members(archive, max_extract_bytes)
        _scan_archive(archive, members, budget)
        manifest = _manifest(archive, members)
        budget.add_manifest(manifest)
        _check_asset_types(archive, members)
        return digest, manifest, members


def _check_asset_types(archive, members):
    for info in members.values():
        ext = info.filename.rsplit(".", 1)[-1].lower()
        if not info.is_dir() and ext in (*IMAGE_EXTENSIONS, "pdf"):
            with archive.open(info) as stream:
                head = stream.read(16)
            if not any(head.startswith(sig) for sig in MAGIC_HEADS[ext]) or (ext == "webp" and head[8:12] != b"WEBP"):
                raise PackageSafetyError(f"附件内容与文件类型不符：{info.filename}")


def import_zip_package(db, upload_dir, package, *, package_name, imported_by, metadata=None,
                       override_batch_metadata=False, max_package_bytes=None,
                       max_extract_bytes=None, max_batch_papers=None, _batch_only=False):
    """自动识别单卷/集合；整批安全预检完成后逐卷独占事务。"""
    if db.in_transaction:
        raise RuntimeError("系统题库导入前必须先提交已有事务")
    _require_editor(db, imported_by)
    if not isinstance(package_name, str) or not package_name.lower().endswith(".zip"):
        raise PackageError("系统题库只允许从 ZIP 试卷包导入")
    package_name = _text(package_name.replace("\\", "/").rsplit("/", 1)[-1], "ZIP 文件名", required=True, limit=200)
    if any(ord(c) < 32 or ord(c) == 127 for c in package_name):
        raise PackageSafetyError("ZIP 文件名不能包含控制字符")
    max_package_bytes = cfg.get("SYSTEM_BANK_MAX_UPLOAD_MB") * 1024 * 1024 if max_package_bytes is None else max_package_bytes
    max_extract_bytes = cfg.get("SYSTEM_BANK_MAX_EXTRACT_MB") * 1024 * 1024 if max_extract_bytes is None else max_extract_bytes
    max_batch_papers = cfg.get("SYSTEM_BANK_MAX_BATCH_PAPERS") if max_batch_papers is None else max_batch_papers
    source = io.BytesIO(package) if isinstance(package, bytes) else package
    source.seek(0)
    _copy_and_hash(source, limit=max_package_bytes)
    source.seek(0)
    try:
        with zipfile.ZipFile(source) as outer:
            members = _members(outer, max_extract_bytes)
            manifest = _manifest(outer, members, identify=True)
            if "format" not in manifest and not _batch_only:
                result = import_package(db, upload_dir, source, package_name=package_name,
                                        imported_by=imported_by, metadata=metadata,
                                        max_package_bytes=max_package_bytes, max_extract_bytes=max_extract_bytes)
                paper = get_paper(db, result.paper_id)
                return ZipImportResult("single", (ZipImportItem(package_name, paper["title"],
                    "duplicate" if result.duplicate else "imported", result.paper_id,
                    result.question_count, paper["subject"], paper["year"], paper["exam_type"]),))
            entries = _batch_entries(manifest, members, max_batch_papers)
            budget = _BatchBudget(max_extract_bytes)
            root = os.path.join(upload_dir, "system_bank")
            os.makedirs(root, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".import_batch_", dir=root) as staging:
                targets = {entry["path"]: os.path.join(staging, f"{i}.zip") for i, entry in enumerate(entries)}
                _scan_archive(outer, members, budget, targets)
                plans = []
                for entry in entries:
                    with open(targets[entry["path"]], "rb") as inner:
                        digest, child, child_members = validate_single_package(inner,
                            max_package_bytes=max_package_bytes, max_extract_bytes=max_extract_bytes, budget=budget)
                        if "sha256" in entry and digest != entry["sha256"].lower():
                            raise PackageSafetyError("集合 sha256 与内层 ZIP 内容不符")
                        prepared, error = None, ""
                        try:
                            prepared = _prepare_package(child, child_members, metadata if override_batch_metadata else {})
                        except PackageSafetyError:
                            raise
                        except PackageError as exc:
                            error = str(exc)
                        exam = child.get("exam") if isinstance(child.get("exam"), dict) else {}
                        title = exam.get("title", "")[:200] if isinstance(exam.get("title"), str) else entry["path"]
                        classification = {}
                        try:
                            classification = _metadata(exam, metadata if override_batch_metadata else {})
                        except PackageError:
                            pass
                        plans.append((entry, digest, prepared, title, error, classification))
                items = []
                for entry, digest, prepared, title, error, classification in plans:
                    if error:
                        items.append(ZipImportItem(entry["path"], title, "failed", error_code="invalid_paper", error=error,
                            subject=classification.get("subject", ""), year=classification.get("year", ""),
                            exam_type=classification.get("exam_type", "")))
                        continue
                    exam = prepared[0]
                    try:
                        with open(targets[entry["path"]], "rb") as inner, zipfile.ZipFile(inner) as archive:
                            result = _store_package(db, upload_dir, archive, prepared,
                                entry["path"].rsplit("/", 1)[-1], digest, imported_by,
                                max_extract_bytes)
                    except (OSError, sqlite3.Error):
                        log.exception("系统题库集合单卷提交失败 user=%s path=%s", imported_by, entry["path"])
                        items.append(ZipImportItem(entry["path"], title, "failed", subject=exam["subject"],
                            year=exam["year"], exam_type=exam["exam_type"], error_code="storage_error",
                            error="该卷提交失败，未收录；请检查存储空间或稍后重试"))
                    else:
                        paper = get_paper(db, result.paper_id)
                        items.append(ZipImportItem(entry["path"], paper["title"],
                            "duplicate" if result.duplicate else "imported", result.paper_id, result.question_count,
                            paper["subject"], paper["year"], paper["exam_type"]))
                return ZipImportResult("batch", tuple(items))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, NotImplementedError, zlib.error):
        raise PackageSafetyError("无效或损坏的 ZIP 文件，请重新导出试卷包") from None


def import_batch_package(db, upload_dir, package, **options):
    return import_zip_package(db, upload_dir, package, _batch_only=True, **options)


def _save_import(db, root, staging, exam, questions, assets, pdfs,
                 package_name, package_hash, content_hash, imported_by):
    storage_key = f"paper_{secrets.token_hex(16)}"
    destination = os.path.join(root, storage_key)
    moved = False
    try:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT id,question_count FROM system_bank_papers "
                              "WHERE package_sha256=? OR content_hash=? OR source_content_hash=?",
                              (package_hash, content_hash, content_hash)).fetchone()
        if existing:
            db.rollback()
            return ImportResult(existing[0], existing[1], True)
        values = dict(exam, **pdfs, question_count=len(questions), storage_key=storage_key,
                      assets_json=_json([{key: asset[key] for key in ("name", "kind", "sha256")} for asset in assets]),
                      package_name=package_name, package_sha256=package_hash,
                      content_hash=content_hash, source_content_hash=content_hash, imported_by=imported_by)
        cursor = db.execute(
            "INSERT INTO system_bank_papers(title,subject,year,exam_type,description,exam_date,full_score,"
            "question_count,storage_key,exam_pdf,answer_pdf,assets_json,package_name,package_sha256,content_hash,source_content_hash,imported_by,ai_marks) "
            "VALUES(:title,:subject,:year,:exam_type,:description,:exam_date,:full_score,:question_count,"
            ":storage_key,:exam_pdf,:answer_pdf,:assets_json,:package_name,:package_sha256,:content_hash,:source_content_hash,:imported_by,:ai_marks)",
            dict(values, ai_marks=ai_marks.dump(exam.get("ai_marks") or [])))
        paper_id = cursor.lastrowid
        for item in questions:
            q = item["data"]
            q_marks = ai_marks.dump(ai_marks.normalize(q.get("ai_marks")))
            cursor = db.execute(
                "INSERT INTO system_bank_questions(paper_id,source_key,ordinal,question_no,stem,answer,"
                "question_json,difficulty,difficulty_source,search_text,ai_marks) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (paper_id, q["key"], item["ordinal"], q["source_no"], q["stem"], q["answer"], _json(q),
                 item["difficulty"], item["difficulty_source"], item["search_text"], q_marks))
            db.executemany("INSERT INTO system_bank_question_tags(question_id,part_key,tag,category) VALUES(?,?,?,?)",
                           [(cursor.lastrowid, *tag) for tag in item["tag_rows"]])
        # 同步到 tags 主表（ref_count++）+ question_tags + tag_cooccurrence
        try:
            from utilities import tags as _tags
            # 1. 批量 UPSERT 主表 + ref_count++
            for item in items:
                for _, _, t, c in item.get("tag_rows", []):
                    _tags.get_or_create_tag(db, t, category=c or "")
            all_new_ids = [r["id"] for r in db.execute(
                "SELECT id FROM tags WHERE ref_count=0").fetchall()]
            db.executemany(
                "UPDATE tags SET ref_count=ref_count+1, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                [(tid,) for tid in all_new_ids])
            # 2. 回填 system_bank_question_tags.tag_id
            rows = db.execute(
                "SELECT id, tag FROM tags WHERE tag IN (SELECT DISTINCT tag FROM system_bank_question_tags)").fetchall()
            tag_to_id = {r["tag"]: r["id"] for r in rows}
            for t, tid in tag_to_id.items():
                db.execute("UPDATE system_bank_question_tags SET tag_id=? WHERE tag=?", (tid, t))
            # 3. 更新 tag_cooccurrence（从 question_json 里抽共现对）
            for item in items:
                q = json.loads(item["question_json"]) if isinstance(item.get("question_json"), str) else item.get("question_json", {})
                pairs = []
                def collect(nodes):
                    for n in (nodes or []):
                        if isinstance(n, dict):
                            ts = sorted(set(tag_names(n.get("tags")) + tag_names(n.get("method_tags"))))
                            for i in range(len(ts)):
                                for j in range(i+1, len(ts)):
                                    pairs.append((ts[i], ts[j]))
                            collect(n.get("subquestions") or n.get("children") or [])
                collect([q])
                if pairs:
                    db.executemany(
                        "INSERT INTO tag_cooccurrence(tag_a,tag_b,co_count,source_count,updated_at)"
                        " VALUES(?,?,1,1,CURRENT_TIMESTAMP)"
                        " ON CONFLICT(tag_a,tag_b) DO UPDATE SET"
                        " co_count=co_count+excluded.co_count,"
                        " source_count=source_count+excluded.source_count,"
                        " updated_at=CURRENT_TIMESTAMP",
                        pairs)
        except Exception:
            import logging as _log
            _log.getLogger(__name__).exception("题库导入后同步 tags 主表失败（不影响导入本身）")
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


def get_paper(db, paper_id):
    row = db.execute("SELECT * FROM system_bank_papers WHERE id=?", (paper_id,)).fetchone()
    if not row:
        return None
    paper = dict(row)
    _paper_metadata(db, [paper])
    return paper


def _question_view(row):
    item = dict(row)
    item["data"] = json.loads(item["question_json"])
    for part in walk_parts(item["data"]):
        # 老 ZIP/历史 AI 写回可能保留 {tag/name, category}；所有角色共用
        # 同一份文字视图，避免 set()/join() 因对象、空项或标量而崩溃。
        part["tags"] = tag_names(part.get("tags"))
        part["method_tags"] = tag_names(part.get("method_tags"))
        part["stem_confidence"] = confidence(part.get("stem_confidence"))
        part["analysis_confidence"] = confidence(part.get("analysis_confidence"))
        if not isinstance(part.get("ai_confidences"), dict):
            part["ai_confidences"] = {}
        else:
            part["ai_confidences"] = {key: confidence(value) for key, value in part["ai_confidences"].items()}
        if not isinstance(part.get("stem_image_meta"), dict):
            part["stem_image_meta"] = {}
        else:
            part["stem_image_meta"]["confidence"] = confidence(part["stem_image_meta"].get("confidence"))
        if not isinstance(part.get("analysis_status"), str):
            part["analysis_status"] = ""
    _decorate_question_metadata(item["data"], item.get("ai_marks"))
    item["own_ai_marks"] = item["data"]["own_ai_marks"]
    item["ai_marks"] = item["data"]["ai_marks"]
    item["is_complete"] = item["data"]["is_complete"]
    item["completeness_issues"] = item["data"]["completeness_issues"]
    item["index_code"] = f"SBQ-{item['id']:06d}"
    item["tags"] = sorted({tag for part in walk_parts(item["data"]) for tag in part.get("tags") or []})
    return item


def get_question(db, question_id):
    row = db.execute("SELECT * FROM system_bank_questions WHERE id=?", (question_id,)).fetchone()
    return _question_view(row) if row else None


ANSWER_REVIEW_VERDICTS = ("correct", "wrong", "missing", "uncertain")


def answer_slots(question):
    """母题及小问的答案槽位，便于外部 AI 定位缺失答案。"""
    return [{"part_key": part["key"], "question_no": part["no"], "answer": part["answer"],
             "has_answer": bool(part["answer"].strip())} for part in walk_parts(question)]


def record_answer_review(db, question_id, *, verdict, part_key="", answer=None, note="",
                         model="", reviewer_id, apply=False):
    """记录一次答案核对；apply=True 且有非空答案时同时写回题库。"""
    if verdict not in ANSWER_REVIEW_VERDICTS:
        raise PackageError("verdict 必须是 " + " / ".join(ANSWER_REVIEW_VERDICTS))
    reviewer = db.execute("SELECT username,role,active FROM users WHERE id=?",
                          (reviewer_id,)).fetchone()
    if not reviewer or reviewer["role"] not in ("admin", "teacher") or not reviewer["active"]:
        raise PackageError("只有启用的管理员或教师可以审阅系统题库答案")
    row = db.execute("SELECT * FROM system_bank_questions WHERE id=?",
                     (question_id,)).fetchone()
    if row is None:
        raise LookupError(f"题目不存在：{question_id}")
    paper = get_paper(db, row["paper_id"])
    ensure_editable(paper)
    question = json.loads(row["question_json"])
    target = question
    if part_key:
        target = next((part for part in walk_parts(question) if part["key"] == part_key), None)
        if target is None:
            keys = "、".join(part["key"] for part in walk_parts(question))
            raise LookupError(f"题目内没有 part_key={part_key}；可用：{keys}")
    previous = target["answer"]
    reviewed = _text(answer, "审阅答案", limit=50000)
    if apply and not reviewed:
        raise PackageError("apply=true 时必须提供非空 answer")
    applied = 0
    if apply:
        target["answer"] = reviewed
        normalized = _questions([question])[0]
        data = normalized["data"]
        db.execute("UPDATE system_bank_questions SET answer=?,question_json=?,search_text=?,"
                   "updated_at=CURRENT_TIMESTAMP WHERE id=?",
                   (data["answer"], _json(data), normalized["search_text"], question_id))
        applied = 1
    cursor = db.execute(
        "INSERT INTO system_bank_answer_reviews(question_id,part_key,verdict,previous_answer,"
        "reviewed_answer,note,model,reviewer_id,reviewer,applied) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (question_id, target["key"], verdict, previous, reviewed,
         _text(note, "审阅说明", limit=5000), _text(model, "模型名称", limit=100),
         reviewer_id, reviewer["username"], applied))
    # 外部 AI 核对即视为该模型校验过这道母题与整卷，按厂商+模型去重。
    marks = ai_marks.normalize(row["ai_marks"])
    if model.strip():
        marks, changed = ai_marks.add(row["ai_marks"], model=model, source="review",
                                      by=reviewer["username"])
        if changed:
            db.execute("UPDATE system_bank_questions SET ai_marks=? WHERE id=?",
                       (ai_marks.dump(marks), question_id))
        paper_marks, paper_changed = ai_marks.add(paper.get("ai_marks"), model=model,
                                                  source="review", by=reviewer["username"])
        if paper_changed:
            db.execute("UPDATE system_bank_papers SET ai_marks=? WHERE id=?",
                       (ai_marks.dump(paper_marks), paper["id"]))
    db.commit()
    return {"review_id": cursor.lastrowid, "question_id": question_id,
            "index_code": f"SBQ-{question_id:06d}", "paper_id": paper["id"],
            "paper_title": paper["title"], "part_key": target["key"],
            "question_no": target["no"], "verdict": verdict, "previous_answer": previous,
            "reviewed_answer": reviewed, "applied": bool(applied),
            "reviewer": reviewer["username"], "model": model, "ai_marks": marks}


def answer_reviews(db, *, question_id=None, paper_id=None, verdict="", page=1, per_page=50):
    clauses, params = [], []
    if question_id:
        clauses.append("r.question_id=?")
        params.append(question_id)
    if paper_id:
        clauses.append("q.paper_id=?")
        params.append(paper_id)
    if verdict:
        clauses.append("r.verdict=?")
        params.append(verdict)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return _paginate(db, "FROM system_bank_answer_reviews r JOIN system_bank_questions q "
                         "ON q.id=r.question_id" + where, params,
                     order="r.id DESC", page=page, per_page=per_page,
                     select="r.*,q.paper_id,q.question_no")


def _check_edit_version(paper, expected_version):
    if not isinstance(expected_version, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_version):
        raise PackageError("缺少有效的编辑版本，请重新打开编辑页面")
    if paper is None or paper["content_hash"] != expected_version:
        raise EditConflict("试卷已被其他人修改，请重新载入最新内容后再保存；本次修改尚未写入")


def ensure_editable(paper):
    if paper.get("workflow_status") in BUSY_WORKFLOW_STATES:
        raise EditConflict("题库后台任务正在处理，请等待停留点或任务完成后再编辑")
    if paper["question_count"] == 0:
        raise EditConflict("试卷尚未完成解构，请先完成题目识别")


def metadata_content_hash(db, paper):
    """使用完整当前内容生成标记更新后的版本，不破坏内容去重语义。"""
    _, raw = _editable_questions(db, paper["id"])
    assets = json.loads(paper["assets_json"])
    if any(not isinstance(asset.get("sha256"), str) for asset in assets):
        _, assets, hashes = _material_assets(paper, cfg.get("STORAGE_DIR"))
    else:
        hashes = {asset["name"]: asset["sha256"] for asset in assets}
    exam = _metadata(dict(paper, ai_marks=paper["own_ai_marks"]), {})
    return _content_hash(exam, _questions(raw), hashes)


def add_selected_ai_marks(db, paper_id, selected, *, vendor, model, edited_by,
                          expected_version, question_id=None):
    """批量标记明确选中的母题/小问；只写直接标记，父级并集在读取时计算。"""
    if db.in_transaction:
        raise RuntimeError("标记前必须先提交已有事务")
    _require_editor(db, edited_by)
    if not ai_marks.is_catalog_model(vendor, model):
        raise PackageError("请从目录选择受支持的 AI 厂商与模型")
    if not isinstance(selected, (list, tuple)) or not 1 <= len(selected) <= 100:
        raise PackageError("请明确选择 1～100 道母题或小问；空选择不会标记整卷")
    if any(not isinstance(value, str) or len(value) > 140 for value in selected):
        raise PackageError("题目选择无效")
    try:
        db.execute("BEGIN IMMEDIATE")
        _require_editor(db, edited_by)
        paper = get_paper(db, paper_id)
        if paper is None:
            raise LookupError("试卷不存在")
        _check_edit_version(paper, expected_version)
        ensure_editable(paper)
        rows = db.execute("SELECT id,question_json,ai_marks FROM system_bank_questions WHERE paper_id=? ORDER BY ordinal",
                          (paper_id,)).fetchall()
        if question_id is not None:
            rows = [row for row in rows if row["id"] == question_id]
            if not rows:
                raise LookupError("母题不存在")
        raw = {row["id"]: json.loads(row["question_json"]) for row in rows}
        root_marks = {row["id"]: row["ai_marks"] for row in rows}
        targets = {}
        for qid, mother in raw.items():
            targets[f"mother:{qid}"] = (qid, mother)
            for part in walk_parts(mother):
                targets[f"part:{part['key']}"] = (qid, part)
        if not set(selected).issubset(targets):
            raise PackageError("所选母题或小问不属于当前页面的试卷/母题")
        username = db.execute("SELECT username FROM users WHERE id=?", (edited_by,)).fetchone()[0]
        selected_parts = {}
        for value in dict.fromkeys(selected):
            qid, part = targets[value]
            for descendant in walk_parts(part):
                selected_parts[(qid, descendant["key"])] = descendant
        changed, changed_questions = 0, set()
        for (qid, _), part in selected_parts.items():
            own = ai_marks.union(root_marks[qid] if part is raw[qid] else None, part.get("ai_marks"))
            marks, added = ai_marks.add(own, vendor=vendor, model=model, by=username)
            if added:
                part["ai_marks"] = marks
                changed += 1
                changed_questions.add(qid)
        for qid in changed_questions:
            db.execute("UPDATE system_bank_questions SET question_json=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                       (_json(raw[qid]), qid))
        version = paper["content_hash"]
        if changed:
            # 标记也参与乐观版本校验，避免并行旧表单/任务覆盖新标记；不动来源摘要。
            version = metadata_content_hash(db, paper)
            db.execute("UPDATE system_bank_papers SET content_hash=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                       (version, paper_id))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return {"selected_parts": len(selected_parts), "added_parts": changed,
            "changed_questions": len(changed_questions), "version": version}


def _remove_selected_parts(question, selected_keys, removed_keys):
    """递归移除 key 命中的子题，并收集被删子树里的全部 key。"""
    kept = []
    for child in question.get("subquestions") or []:
        if child.get("key") in selected_keys:
            removed_keys.update(part["key"] for part in walk_parts(child))
            continue
        _remove_selected_parts(child, selected_keys, removed_keys)
        kept.append(child)
    question["subquestions"] = kept


def delete_questions(db, paper_id, selected, *, deleted_by, expected_version):
    """按明确勾选删除母题或小问；勾选母题即连同其全部小问一起删除。"""
    if db.in_transaction:
        raise RuntimeError("删除题库题目之前必须先提交已有事务")
    _require_editor(db, deleted_by)
    if not isinstance(selected, (list, tuple)) or not 1 <= len(selected) <= 100:
        raise PackageError("请明确选择 1～100 道母题或小问")
    if any(not isinstance(value, str) or len(value) > 140 for value in selected):
        raise PackageError("题目选择无效")
    try:
        db.execute("BEGIN IMMEDIATE")
        _require_editor(db, deleted_by)
        paper = get_paper(db, paper_id)
        if paper is None:
            raise LookupError("试卷不存在")
        _check_edit_version(paper, expected_version)
        ensure_editable(paper)
        rows = db.execute("SELECT id,question_json FROM system_bank_questions "
                          "WHERE paper_id=? ORDER BY ordinal", (paper_id,)).fetchall()
        raw = {row["id"]: json.loads(row["question_json"]) for row in rows}
        targets = {}
        for qid, mother in raw.items():
            targets[f"mother:{qid}"] = ("mother", qid, mother)
            for part in walk_parts(mother):
                if part is mother:
                    continue
                targets[f"part:{part['key']}"] = ("part", qid, part)
        if not set(selected).issubset(targets):
            raise PackageError("所选母题或小问不属于当前页面的试卷/母题")
        delete_mother_ids, delete_parts = set(), {}
        for value in dict.fromkeys(selected):
            kind, qid, part = targets[value]
            if kind == "mother":
                delete_mother_ids.add(qid)
            else:
                delete_parts.setdefault(qid, set()).add(part["key"])
        remaining = [qid for qid in raw if qid not in delete_mother_ids]
        if not remaining:
            raise PackageError("不能删除试卷的全部母题，请至少保留一道母题")
        deleted_parts = 0
        for qid, keys in delete_parts.items():
            if qid in delete_mother_ids:
                continue
            removed_keys = set()
            _remove_selected_parts(raw[qid], keys, removed_keys)
            if not removed_keys:
                continue
            deleted_parts += len(removed_keys)
            item = _questions([raw[qid]])[0]
            q = item["data"]
            db.execute("UPDATE system_bank_questions SET question_no=?,stem=?,answer=?,question_json=?,"
                       "difficulty=?,difficulty_source=?,search_text=?,updated_at=CURRENT_TIMESTAMP "
                       "WHERE id=? AND paper_id=?",
                       (q["source_no"], q["stem"], q["answer"], _json(q), item["difficulty"],
                        item["difficulty_source"], item["search_text"], qid, paper_id))
            db.execute("DELETE FROM system_bank_question_tags WHERE question_id=?", (qid,))
            db.executemany("INSERT INTO system_bank_question_tags(question_id,part_key,tag,category) VALUES(?,?,?,?)",
                           [(qid, *tag) for tag in item["tag_rows"]])
            # 学生在个人题库里勾选过被删小问时同步收敛，避免残留失效 key。
            for review in db.execute("SELECT id,selected_parts FROM student_bank_question_reviews "
                                     "WHERE question_id=?", (qid,)):
                try:
                    parts = json.loads(review["selected_parts"] or "[]")
                except (TypeError, ValueError):
                    parts = []
                if not isinstance(parts, list):
                    continue
                kept = [key for key in parts if str(key) not in removed_keys]
                if len(kept) != len(parts):
                    db.execute("UPDATE student_bank_question_reviews SET selected_parts=?,"
                               "updated_at=CURRENT_TIMESTAMP WHERE id=?", (_json(kept), review["id"]))
        for qid in delete_mother_ids:
            db.execute("DELETE FROM student_bank_question_reviews WHERE question_id=?", (qid,))
            db.execute("DELETE FROM system_bank_question_tags WHERE question_id=?", (qid,))
            db.execute("DELETE FROM system_bank_questions WHERE id=? AND paper_id=?", (qid, paper_id))
        current = get_paper(db, paper_id)
        if current is None:
            raise LookupError("试卷不存在")
        version = metadata_content_hash(db, current)
        db.execute("UPDATE system_bank_papers SET question_count=?,content_hash=?,updated_at=CURRENT_TIMESTAMP "
                   "WHERE id=?", (len(remaining), version, paper_id))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return {"deleted_mothers": len(delete_mother_ids), "deleted_parts": deleted_parts,
            "remaining_mothers": len(remaining), "version": version}


def _editable_questions(db, paper_id):
    rows = db.execute("SELECT * FROM system_bank_questions WHERE paper_id=? ORDER BY ordinal", (paper_id,)).fetchall()
    categories = {(row["question_id"], row["part_key"], row["tag"]): row["category"] for row in db.execute(
        "SELECT t.* FROM system_bank_question_tags t JOIN system_bank_questions q ON q.id=t.question_id WHERE q.paper_id=?",
        (paper_id,))}
    data = []
    for row in rows:
        question = json.loads(row["question_json"])
        own_marks = ai_marks.union(row["ai_marks"], question.get("ai_marks"))
        if own_marks:
            question["ai_marks"] = own_marks
        for part in walk_parts(question):
            # 编辑/导出仍保留分类，关系表优先，缺少索引时沿用历史对象中的分类。
            part["tags"] = [{"tag": tag, "category": categories.get((row["id"], part["key"], tag), category)}
                            for tag, category in _read_tag_entries(part.get("tags"))]
        data.append(question)
    return rows, data


def _material_assets(paper, upload_dir):
    if not re.fullmatch(r"paper_[0-9a-f]{32}", paper["storage_key"]):
        raise PackageError("题库附件目录无效")
    directory = os.path.abspath(os.path.join(upload_dir, "system_bank", paper["storage_key"]))
    if not os.path.isdir(directory) or os.path.islink(directory):
        raise PackageError("题库附件目录不存在或无效")
    directory = os.path.realpath(directory)
    assets = json.loads(paper["assets_json"])
    hashes = {}
    for asset in assets:
        name = _safe_member(asset["name"])
        if "/" in name or asset["kind"] not in ("image", "exam_pdf", "answer_pdf"):
            raise PackageError("题库附件清单无效")
        path = os.path.join(directory, name)
        if not os.path.isfile(path) or os.path.realpath(path) != path:
            raise PackageError(f"题库附件不存在或路径无效：{name}")
        digest = asset.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            # 兼容早期包：只在首次编辑时补入摘要，GET 不写数据。
            with open(path, "rb") as source:
                digest = _copy_and_hash(source, limit=cfg.get("SYSTEM_BANK_MAX_EXTRACT_MB") * 1024 * 1024)
            asset["sha256"] = digest
        hashes[name] = digest
    return directory, assets, hashes


def _apply_question_changes(question, changes):
    parts = {part["key"]: part for part in walk_parts(question)}
    if not isinstance(changes, dict) or not set(changes).issubset(parts):
        raise PackageError("修改只能针对当前母题及其已有小问")
    input_changed = False
    for key, values in changes.items():
        part = parts[key]
        if not isinstance(values, dict) or not set(values).issubset((*QUESTION_EDIT_FIELDS, *IMAGE_FIELDS)):
            raise PackageError("不能新增题目、修改题目 key 或改变小问结构")
        for field, value in values.items():
            old_value = part.get(field)
            if field in IMAGE_FIELDS:
                if not isinstance(value, list) or any(not isinstance(name, str) or name not in part[field] for name in value):
                    raise PackageError("保留的附图必须来自当前题目，不能填写外部文件路径")
                part[field] = list(dict.fromkeys(value))
                changed = part[field] != old_value
                if changed:
                    part[field[:-1] + "_meta"] = {"status": "manual"}
            elif field == "tags":
                old = dict(_tags(part.get("tags")))
                part[field] = [{"tag": tag, "category": category or old.get(tag, "")}
                               for tag, category in _tags(value)]
                changed = list(old) != [tag for tag, _ in _tags(part[field])]
            elif field == "source_no":
                part[field] = _text(value, "题号", required=True, limit=120)
                changed = part[field] != old_value
            elif field == "difficulty":
                part[field] = None if value in (None, "", 0, "0") and not isinstance(value, bool) else _number(value, "题目难度", 1, 5)
                changed = part[field] != old_value
            elif field == "needs_image":
                if type(value) is not bool:
                    raise PackageError("配图需求必须为 true 或 false")
                part[field] = value
                changed = part[field] != old_value
            else:
                part[field] = _text(value, "题目内容", limit=50000)
                changed = part[field] != old_value
            if changed and field in ("answer", "solution", "method", "tags", "difficulty"):
                manual = part.get("manual_metadata_fields")
                manual = manual if isinstance(manual, list) else []
                part["manual_metadata_fields"] = list(dict.fromkeys([*manual, field]))
            if changed and field in ("stem", "source_no"):
                part["stem_confidence"] = None
                part["stem_source"] = "manual"
            input_changed |= changed and field in ("source_no", "stem", "answer", "needs_image", *IMAGE_FIELDS)
    if input_changed:
        invalidate_generated(question)
    return parts


def invalidate_generated(question):
    for part in walk_parts(question):
        if part.get("generation_input_signature") or part.get("analysis_suggestion"):
            part.update(analysis_status="stale", analysis_reason="题干、图或参考答案已修改，请手动重新生成",
                        generation_input_signature="", analysis_reviewed=False)


def _prepare_edit_images(parts, uploads, staging):
    if not isinstance(uploads, dict) or not set(uploads).issubset(parts):
        raise PackageError("附图只能上传到当前母题及其已有小问")
    assets, total_size = [], 0
    for key, fields in uploads.items():
        if not isinstance(fields, dict) or not set(fields).issubset(IMAGE_FIELDS):
            raise PackageError("附图位置无效")
        for field, files in fields.items():
            if not isinstance(files, (list, tuple)):
                raise PackageError("附图上传格式无效")
            for file in files:
                filename = getattr(file, "filename", None)
                if not isinstance(filename, str) or "." not in filename or filename.rsplit(".", 1)[-1].lower() not in IMAGE_EXTENSIONS:
                    raise PackageError("题目附图只支持 PNG / JPEG / WebP；试卷请使用 ZIP 或单试卷 PDF 入口")
                if len(assets) >= MAX_EDIT_IMAGES:
                    raise PackageError(f"一次编辑最多上传 {MAX_EDIT_IMAGES} 张附图")
                ext = filename.rsplit(".", 1)[-1].lower()
                file.stream.seek(0, os.SEEK_END)
                size = file.stream.tell()
                total_size += size
                if size > MAX_EDIT_IMAGE_BYTES or total_size > cfg.get("MAX_UPLOAD_MB") * 1024 * 1024:
                    raise PackageError("单张附图不能超过 5MB，上传总量也不能超过常规附件限制")
                file.stream.seek(0)
                head = file.stream.read(16)
                if not any(head.startswith(sig) for sig in MAGIC_HEADS[ext]) or (ext == "webp" and head[8:12] != b"WEBP"):
                    raise PackageError("附图内容与文件类型不符")
                file.stream.seek(0)
                name = f"image_edit_{secrets.token_hex(16)}.{ext}"
                with open(os.path.join(staging, name), "xb") as target:
                    digest = _copy_and_hash(file.stream, target, limit=MAX_EDIT_IMAGE_BYTES)
                assets.append({"name": name, "kind": "image", "sha256": digest})
                parts[key][field].append(name)
                parts[key][field[:-1] + "_meta"] = {"status": "manual"}
    return assets


def edit_paper(db, upload_dir, paper_id, changes, *, edited_by, expected_version):
    """编辑试卷信息；全局教师可编辑，保留原始 ZIP 和全部母题 ID。"""
    if not isinstance(changes, dict) or not set(changes).issubset(PAPER_EDIT_FIELDS):
        raise PackageError("试卷信息包含不可编辑的字段")
    return _edit_material(db, upload_dir, paper_id, changes, edited_by, expected_version)


def edit_question(db, upload_dir, question_id, changes, *, edited_by, expected_version, uploads=None):
    """编辑一整道母题及其已有小问，原地更新索引/标签，绝不重建学生收录。"""
    row = db.execute("SELECT paper_id FROM system_bank_questions WHERE id=?", (question_id,)).fetchone()
    if row is None:
        raise LookupError("母题不存在")
    return _edit_material(db, upload_dir, row["paper_id"], {}, edited_by, expected_version,
                          question_id=question_id, changes=changes, uploads=uploads or {})


def delete_paper(db, upload_dir, paper_id, *, deleted_by, confirmed_title):
    """管理员确认后删除一整卷；活动工作流拒绝删除，附件与数据库保持回滚保护。"""
    if db.in_transaction:
        raise RuntimeError("删除题库试卷前必须先提交已有事务")
    _require_editor(db, deleted_by)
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
                                     (not os.path.isdir(directory) or os.path.realpath(directory) != directory)):
        raise PackageError("题库附件目录无效，拒绝删除")
    if os.path.commonpath((root, directory)) != root:
        raise PackageError("题库附件目录越界，拒绝删除")

    quarantined = None
    try:
        db.execute("BEGIN IMMEDIATE")
        _require_editor(db, deleted_by)
        current = get_paper(db, paper_id)
        if current is None:
            raise LookupError("试卷不存在")
        if current["title"] != confirmed_title:
            raise EditConflict("试卷标题已变化，请刷新后重新确认删除")
        if current["workflow_status"] in {"parse_queued", "parsing", "generation_queued", "generating"}:
            raise EditConflict("试卷正在解构或生成资料；请等待任务结束后再删除")
        if os.path.lexists(directory):
            quarantine = os.path.join(root, ".delete_" + secrets.token_hex(16))
            os.rename(directory, quarantine)
            quarantined = quarantine
        # Explicitly remove dependants as a compatibility safeguard: some
        # deployed SQLite connections may not have foreign_keys enabled.
        db.execute("DELETE FROM student_bank_question_reviews WHERE question_id IN "
                   "(SELECT id FROM system_bank_questions WHERE paper_id=?)", (paper_id,))
        db.execute("DELETE FROM system_bank_question_tags WHERE question_id IN "
                   "(SELECT id FROM system_bank_questions WHERE paper_id=?)", (paper_id,))
        db.execute("DELETE FROM system_bank_questions WHERE paper_id=?", (paper_id,))
        cursor = db.execute("DELETE FROM system_bank_papers WHERE id=?", (paper_id,))
        if cursor.rowcount != 1:
            raise LookupError("试卷不存在")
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
            # The database record is gone and quarantined files are no longer
            # addressable through the application. Keep a clear operational log.
            log.exception("系统题库附件清理失败 paper=%s path=%s", paper_id, quarantined)
            return False
    return True


def _edit_material(db, upload_dir, paper_id, metadata_changes, edited_by, expected_version,
                   *, question_id=None, changes=None, uploads=None):
    if db.in_transaction:
        raise RuntimeError("系统题库编辑前必须先提交已有事务")
    _require_editor(db, edited_by)
    paper = get_paper(db, paper_id)
    if paper is None:
        raise LookupError("试卷不存在")
    _check_edit_version(paper, expected_version)
    ensure_editable(paper)
    exam = _metadata(dict(paper, **metadata_changes), {})
    rows, questions = _editable_questions(db, paper_id)
    directory, assets, hashes = _material_assets(paper, upload_dir)
    target_index, parts = None, {}
    if question_id is not None:
        target_index = next((i for i, row in enumerate(rows) if row["id"] == question_id), None)
        if target_index is None:
            raise LookupError("母题不存在")
        parts = _apply_question_changes(questions[target_index], changes)
    context = (tempfile.TemporaryDirectory(prefix=".edit_", dir=os.path.dirname(directory))
               if uploads else nullcontext(None))
    with context as staging:
        new_assets = _prepare_edit_images(parts, uploads, staging) if uploads else []
        if new_assets:
            invalidate_generated(questions[target_index])
        assets.extend(new_assets)
        hashes.update({asset["name"]: asset["sha256"] for asset in new_assets})
        normalized = _questions(questions)
        content_hash = _content_hash(exam, normalized, hashes)
        moved = []
        try:
            db.execute("BEGIN IMMEDIATE")
            _require_editor(db, edited_by)
            current = get_paper(db, paper_id)
            _check_edit_version(current, expected_version)
            ensure_editable(current)
            if db.execute("SELECT 1 FROM system_bank_papers WHERE id<>? AND "
                          "(content_hash=? OR source_content_hash=?)", (paper_id, content_hash, content_hash)).fetchone():
                raise PackageError("修改后的试卷与题库已有资料重复，未保存本次修改")
            if target_index is not None:
                item = normalized[target_index]
                q = item["data"]
                db.execute("UPDATE system_bank_questions SET question_no=?,stem=?,answer=?,question_json=?,"
                           "difficulty=?,difficulty_source=?,search_text=?,updated_at=CURRENT_TIMESTAMP "
                           "WHERE id=? AND paper_id=?",
                           (q["source_no"], q["stem"], q["answer"], _json(q), item["difficulty"],
                            item["difficulty_source"], item["search_text"], question_id, paper_id))
                db.execute("DELETE FROM system_bank_question_tags WHERE question_id=?", (question_id,))
                db.executemany("INSERT INTO system_bank_question_tags(question_id,part_key,tag,category) VALUES(?,?,?,?)",
                               [(question_id, *tag) for tag in item["tag_rows"]])
            db.execute("UPDATE system_bank_papers SET title=:title,subject=:subject,year=:year,exam_type=:exam_type,"
                       "description=:description,exam_date=:exam_date,full_score=:full_score,assets_json=:assets_json,"
                       "content_hash=:content_hash,updated_at=CURRENT_TIMESTAMP WHERE id=:id",
                       dict(exam, assets_json=_json(assets), content_hash=content_hash, id=paper_id))
            for asset in new_assets:
                path = os.path.join(directory, asset["name"])
                if os.path.lexists(path):
                    raise FileExistsError("题库附图名称冲突")
                os.rename(os.path.join(staging, asset["name"]), path)
                moved.append(path)
            db.commit()
        except BaseException:
            db.rollback()
            for path in moved:
                os.remove(path)
            raise
    return get_paper(db, paper_id)


def _paginate(db, table_sql, params, *, order, page, per_page, select="*"):
    per_page = max(1, min(100, int(per_page)))
    total = db.execute(f"SELECT COUNT(*) {table_sql}", params).fetchone()[0]
    pages = max(1, (total + per_page - 1) // per_page)
    page = max(1, min(pages, int(page)))
    rows = db.execute(f"SELECT {select} {table_sql} ORDER BY {order} LIMIT ? OFFSET ?",
                      [*params, per_page, (page - 1) * per_page]).fetchall()
    return {"rows": [dict(row) for row in rows], "total": total,
            "page": page, "pages": pages, "per_page": per_page}


def _classification_filters(subject, year, exam_type, prefix=""):
    clauses, params = [], []
    for name, value in (("subject", subject), ("year", year), ("exam_type", exam_type)):
        if value:
            clauses.append(f"{prefix}{name}=?")
            params.append(value)
    return clauses, params


def list_papers(db, *, q="", subject="", year=0, exam_type="", page=1, per_page=20):
    clauses, params = _classification_filters(subject, year, exam_type)
    for word in _text(q, "搜索词", limit=200).split():
        clauses.append("instr(lower(title || char(10) || description), lower(?))>0")
        params.append(word)
    sql = "FROM system_bank_papers" + (" WHERE " + " AND ".join(clauses) if clauses else "")
    result = _paginate(db, sql, params, order="year DESC,created_at DESC,id DESC", page=page, per_page=per_page,
                       select="id,title,subject,year,exam_type,description,question_count,exam_date,"
                              "created_at,source_type,workflow_status,ai_marks")
    _paper_metadata(db, result["rows"])
    return result


def paper_questions(db, paper_id, *, page=1, per_page=20):
    result = _paginate(db, "FROM system_bank_questions WHERE paper_id=?", [paper_id],
                       order="ordinal", page=page, per_page=per_page)
    result["rows"] = [_question_view(row) for row in result["rows"]]
    return result


def tree(db):
    subjects = {}
    for row in db.execute(
            "SELECT subject,year,exam_type,COUNT(*) AS count FROM system_bank_papers "
            "GROUP BY subject,year,exam_type ORDER BY subject,year DESC,exam_type"):
        subject = subjects.setdefault(row["subject"], {"name": row["subject"], "count": 0, "years": {}})
        year = subject["years"].setdefault(row["year"], {"year": row["year"], "count": 0, "types": []})
        year["types"].append({"name": row["exam_type"], "count": row["count"]})
        year["count"] += row["count"]
        subject["count"] += row["count"]
    for subject in subjects.values():
        subject["years"] = list(subject["years"].values())
    return list(subjects.values())


def stats(db):
    return dict(db.execute("SELECT COUNT(*) AS papers,COUNT(DISTINCT subject) AS subjects,"
                           "COALESCE(SUM(question_count),0) AS questions FROM system_bank_papers").fetchone())


def search_questions(db, *, q="", tags=(), difficulty_min=None, difficulty_max=None,
                     subject="", year=0, exam_type="", page=1, per_page=20):
    """未来检索服务：多个标签为 AND；小问标签命中也只返回一条母题。"""
    clauses, params = _classification_filters(subject, year, exam_type, "p.")
    for word in _text(q, "搜索词", limit=200).split():
        clauses.append("instr(lower(b.search_text), lower(?))>0")
        params.append(word)
    tag_values = [tags] if isinstance(tags, str) else list(tags)
    if len(tag_values) > 50:
        raise ValueError("最多选择 50 个知识点标签")
    for tag in dict.fromkeys(_text(tag, "知识点标签", required=True, limit=120) for tag in tag_values):
        clauses.append("EXISTS(SELECT 1 FROM system_bank_question_tags t WHERE t.question_id=b.id AND t.tag=?)")
        params.append(tag)
    low = _number(difficulty_min, "最低难度", 1, 5)
    high = _number(difficulty_max, "最高难度", 1, 5)
    if low is not None and high is not None and low > high:
        raise ValueError("最低难度不能高于最高难度")
    for op, value in ((">=", low), ("<=", high)):
        if value is not None:
            clauses.append(f"b.difficulty{op}?")
            params.append(value)
    sql = "FROM system_bank_questions b JOIN system_bank_papers p ON p.id=b.paper_id"
    sql += " WHERE " + " AND ".join(clauses) if clauses else ""
    result = _paginate(db, sql, params, order="p.year DESC,p.id DESC,b.ordinal", page=page, per_page=per_page,
                       select="b.*,p.title AS paper_title,p.subject,p.year,p.exam_type")
    result["rows"] = [_question_view(row) for row in result["rows"]]
    return result


def _part_method_tags(question):
    """汇总母题内所有小问的解法标签与短解法名称，用于同解法关联。"""
    tags, methods = set(), set()
    for part in walk_parts(question or {}):
        tags.update(tag_names(part.get("method_tags")))
        method = part.get("method")
        if isinstance(method, str):
            normalized = re.sub(r"\s+", "", method)
            if 0 < len(normalized) <= 20:
                methods.add(normalized)
    return tags, methods


def _stem_preview(text, limit=90):
    collapsed = re.sub(r"\s+", " ", str(text or "")).strip()
    # 公式必须完整交给 KaTeX；数学预览由前端排版，不能在分数/定界符中间切字。
    if any(marker in collapsed for marker in ("$", r"\(", r"\[")):
        return collapsed
    return collapsed if len(collapsed) <= limit else collapsed[:limit] + "…"


def related_questions(db, question, limit=5):
    """为一道母题找同科目相似题：知识点标签、解法标签/方法、难度接近度。

    返回 3～5 条左右即可；没有共同知识点或解法时，若本题也没有标签，
    则退化为同科目、难度/考试类型接近的题目，避免空面板。
    """
    limit = max(0, min(10, int(limit or 0)))
    if limit == 0:
        return []
    paper = get_paper(db, question["paper_id"])
    if paper is None:
        return []
    own_tags = {row["tag"] for row in db.execute(
        "SELECT tag FROM system_bank_question_tags WHERE question_id=?", (question["id"],))}
    own_method_tags, own_methods = _part_method_tags(question.get("data") or {})
    own_difficulty = question.get("difficulty")
    has_signals = bool(own_tags or own_method_tags or own_methods)
    candidates = db.execute(
        "SELECT b.id,b.paper_id,b.question_no,b.stem,b.difficulty,b.question_json,"
        "p.title AS paper_title,p.subject,p.year,p.exam_type "
        "FROM system_bank_questions b JOIN system_bank_papers p ON p.id=b.paper_id "
        "WHERE p.subject=? AND b.id<>?", (paper["subject"], question["id"])).fetchall()
    if not candidates:
        return []
    candidate_tags = {}
    for row in db.execute(
            "SELECT t.question_id,t.tag FROM system_bank_question_tags t "
            "JOIN system_bank_questions b ON b.id=t.question_id "
            "JOIN system_bank_papers p ON p.id=b.paper_id "
            "WHERE p.subject=? AND b.id<>?", (paper["subject"], question["id"])):
        candidate_tags.setdefault(row["question_id"], set()).add(row["tag"])
    scored = []
    for row in candidates:
        tags = candidate_tags.get(row["id"], set())
        shared_tags = own_tags & tags
        try:
            data = json.loads(row["question_json"])
        except (TypeError, ValueError):
            data = {}
        method_tags, methods = _part_method_tags(data)
        shared_method_tags = own_method_tags & method_tags
        shared_methods = own_methods & methods
        if has_signals and not (shared_tags or shared_method_tags or shared_methods):
            continue
        score, reasons = 0.2, []
        if shared_tags:
            score += 3.0 * min(len(shared_tags), 3) + 2.0 * len(shared_tags) / max(1, len(own_tags | tags))
            reasons.append("共同知识点：" + "、".join(sorted(shared_tags)[:3]))
        if shared_method_tags or shared_methods:
            score += 2.0 * min(len(shared_method_tags) + len(shared_methods), 3)
            reasons.append("同解法：" + "、".join(sorted(shared_method_tags | shared_methods)[:2]))
        gap = None
        if own_difficulty is not None and row["difficulty"] is not None:
            gap = abs(float(own_difficulty) - float(row["difficulty"]))
            if gap < 0.01:
                score += 1.0
                reasons.append("难度相同：%g / 5" % row["difficulty"])
            elif gap <= 1:
                score += 0.5
                reasons.append("难度接近：%g / 5" % row["difficulty"])
        if row["exam_type"] == paper["exam_type"]:
            score += 0.3
        if not has_signals:
            reasons.insert(0, "同科目" + (" · 同考试类型" if row["exam_type"] == paper["exam_type"] else ""))
        stem = row["stem"] or next(
            (part.get("stem") for part in walk_parts(data) if part.get("stem")), "")
        scored.append({
            "id": row["id"],
            "index_code": f"SBQ-{row['id']:06d}",
            "question_no": row["question_no"],
            "stem": _stem_preview(stem),
            "difficulty": row["difficulty"],
            "paper_id": row["paper_id"],
            "paper_title": row["paper_title"],
            "subject": row["subject"],
            "year": row["year"],
            "exam_type": row["exam_type"],
            "score": round(score, 2),
            "reasons": reasons,
        })
    scored.sort(key=lambda item: (-item["score"], item["id"]))
    return scored[:limit]


def collect_for_review(db, student_id, question_ids):
    """预留学生批量收录：首次为 open（待复习）；重复勾选不重置复习状态。

    验证整批母题 ID 后写入。调用方必须使用已登录学生身份，并自行 commit。
    """
    if not db.execute("SELECT 1 FROM users WHERE id=? AND role='student' AND active=1", (student_id,)).fetchone():
        raise ValueError("学生账号不可用")
    values = list(question_ids)
    if not values or len(values) > 100 or any(type(qid) is not int or qid <= 0 for qid in values):
        raise ValueError("请选择 1～100 道有效母题")
    ids = list(dict.fromkeys(values))
    placeholders = ",".join("?" for _ in ids)
    if db.execute(f"SELECT COUNT(*) FROM system_bank_questions WHERE id IN ({placeholders})", ids).fetchone()[0] != len(ids):
        raise ValueError("所选题目不存在")
    started = not db.in_transaction
    if started:
        db.execute("BEGIN")
    db.execute("SAVEPOINT bank_collect")
    try:
        added = 0
        for qid in ids:
            added += db.execute("INSERT INTO student_bank_question_reviews(student_id,question_id,status) "
                                "VALUES(?,?,'open') ON CONFLICT(student_id,question_id) DO NOTHING",
                                (student_id, qid)).rowcount
        db.execute("RELEASE bank_collect")
        return added
    except BaseException:
        db.execute("ROLLBACK TO bank_collect")
        db.execute("RELEASE bank_collect")
        if started:
            db.rollback()
        raise


def example_package():
    manifest = {"version": "1.0", "exam": {"title": "示例数学试卷（请替换后导入）", "subject": "数学",
                "year": 2026, "exam_type": "模拟考试", "full_score": 100}, "files": {}, "images": [],
                "questions": [
                    {"key": "q0", "no": "1", "stem": "求函数 $f(x)=2x+1$ 在 $x=3$ 时的值。",
                     "answer": "$f(3)=7$", "tags": ["一次函数"], "difficulty": 1},
                    {"key": "q1", "no": "2", "stem": "已知长方形长为 $a$，宽为 $b$。", "subquestions": [
                        {"key": "q1.1", "no": "(1)", "stem": "写出面积公式。", "answer": "$S=ab$",
                         "tags": ["长方形面积"], "difficulty": 1},
                        {"key": "q1.2", "no": "(2)", "stem": "当 $a=4,b=3$ 时求面积。", "answer": "$S=12$",
                         "tags": ["长方形面积", "代数运算"], "difficulty": 2}]}]}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return output.getvalue()


def example_batch_package():
    first = example_package()
    with zipfile.ZipFile(io.BytesIO(first)) as archive:
        child = json.loads(archive.read("manifest.json"))
    child["exam"].update(title="示例物理试卷（请替换后导入）", subject="物理", year=2025)
    second = io.BytesIO()
    with zipfile.ZipFile(second, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(child, ensure_ascii=False))
    papers = {"papers/math.zip": first, "papers/physics.zip": second.getvalue()}
    manifest = {"format": BATCH_FORMAT, "version": "1.0", "title": "系统题库集合示例",
                "papers": [{"path": path, "sha256": hashlib.sha256(data).hexdigest(),
                            "size_bytes": len(data)} for path, data in papers.items()]}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for path, data in papers.items():
            archive.writestr(path, data)
    return output.getvalue()
