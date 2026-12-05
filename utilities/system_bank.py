# -*- coding: utf-8 -*-
"""系统题库：安全 ZIP 导入、母题索引和后续学生检索/收录的数据底座。

不依赖课程；ZIP 离线导入，PDF/AI 工作流另见 system_bank_workflow。保留母题 ID。
导入/编辑独占自己的事务；学生收录服务由调用方提交，当前没有学生 HTTP 入口。
"""
import hashlib
import io
import json
import math
import os
import re
import secrets
import shutil
import stat
import tempfile
import zipfile
import zlib
from contextlib import nullcontext
from dataclasses import dataclass

import config as cfg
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
            "道德与法治", "科学", "思想政治")
EXAM_TYPES = ("高考", "中考", "模拟考试", "期中考试", "期末考试", "月考", "学业水平考试", "竞赛")
PAPER_EDIT_FIELDS = ("title", "subject", "year", "exam_type", "description", "exam_date", "full_score")
QUESTION_EDIT_FIELDS = ("source_no", "stem", "answer", "solution", "method", "hint", "tags", "difficulty", "needs_image")
IMAGE_FIELDS = ("stem_images", "answer_images")
MAX_EDIT_IMAGES = 20
MAX_EDIT_IMAGE_BYTES = 5 * 1024 * 1024


class PackageError(ValueError):
    """可直接显示给导入者的格式/安全错误。"""


class EditConflict(ValueError):
    """编辑版本已过期，不能静默覆盖其他教师的修改。"""


def _require_editor(db, user_id):
    if not db.execute("SELECT 1 FROM users WHERE id=? AND active=1 AND role IN ('admin','teacher')",
                      (user_id,)).fetchone():
        raise PackageError("只有启用的管理员或教师可以维护系统题库")


def can_read_source(user, paper):
    return user["role"] == "admin" or (user["role"] == "teacher" and user["id"] == paper["imported_by"])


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
            any(c in name for c in ("\\", ":", "\x00", "\r", "\n")) or name.startswith("/"):
        raise PackageError("ZIP 包含不安全的文件路径")
    if any(part in ("", ".", "..") for part in name.rstrip("/").split("/")):
        raise PackageError("ZIP 包含不安全的文件路径")
    return name


def _members(archive, max_extract_bytes):
    infos = archive.infolist()
    if len(infos) > MAX_MEMBERS:
        raise PackageError(f"ZIP 文件数不能超过 {MAX_MEMBERS}")
    members, total = {}, 0
    for info in infos:
        # orig_filename 保留 NUL 截断前的名字；不能只检查 filename。
        _safe_member(info.orig_filename)
        name = info.filename
        if name in members:
            raise PackageError("ZIP 包含重复的文件路径")
        mode = stat.S_IFMT(info.external_attr >> 16)
        if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise PackageError("ZIP 不能包含符号链接或特殊文件")
        if info.flag_bits & 1:
            raise PackageError("不支持加密 ZIP，请先解密后导入")
        total += info.file_size
        if total > max_extract_bytes:
            raise PackageError("ZIP 解压后的总大小超过限制")
        if info.file_size > 1024 * 1024 and info.file_size > max(1, info.compress_size) * 1000:
            raise PackageError("ZIP 文件解压比例异常")
        members[name] = info
    return members


def _unique_json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PackageError("manifest.json 包含重复字段")
        result[key] = value
    return result


def _invalid_json_constant(_):
    raise PackageError("manifest.json 不能包含 NaN 或 Infinity")


def _json_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise PackageError("manifest.json 的数字必须是有限值")
    return number


def _manifest(archive, members):
    member = members.get("manifest.json")
    if member is None or member.is_dir():
        raise PackageError("ZIP 根目录缺少 manifest.json；不能只压缩 PDF 导入")
    if member.file_size > MAX_MANIFEST_BYTES:
        raise PackageError("manifest.json 超过 5MB 限制")
    try:
        value = json.loads(archive.read(member).decode("utf-8-sig"),
                           object_pairs_hook=_unique_json_pairs,
                           parse_constant=_invalid_json_constant, parse_float=_json_float)
        _json(value).encode("utf-8")  # 拒绝 JSON 转义里的孤立代理字符。
    except PackageError:
        raise
    except (UnicodeError, ValueError, RecursionError):
        raise PackageError("manifest.json 必须是有效的 UTF-8 JSON") from None
    if not isinstance(value, dict) or not isinstance(value.get("version"), str) or value["version"] not in MANIFEST_VERSIONS:
        raise PackageError("仅支持 GradeLogy 1.0 / 1.1 试卷 ZIP 包")
    return value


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


def walk_parts(question):
    """母题与小问顺序遍历；只用于经过导入校验的结构。"""
    yield question
    for part in question.get("subquestions") or []:
        yield from walk_parts(part)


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
            raise PackageError("ZIP 或解压文件大小超过限制")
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
            exam = _metadata(manifest.get("exam"), metadata or {})
            questions = _questions(manifest.get("questions"))
            assets, pdfs = _assets(manifest, questions, members)
            if sum(members[asset["member"]].file_size for asset in assets) > max_extract_bytes:
                raise PackageError("ZIP 引用附件的解压总大小超过限制")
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
                # 原始 ZIP 仅供管理员及导入者追溯；私有 AI 内容不解压、不计费。
                source.seek(0)
                with open(os.path.join(staging, "source.zip"), "xb") as target:
                    _copy_and_hash(source, target, limit=max_package_bytes)
                content_hash = _content_hash(exam, questions, hashes)
                return _save_import(db, root, staging, exam, questions, assets, pdfs,
                                    package_name, package_hash, content_hash, imported_by)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, NotImplementedError, zlib.error):
        raise PackageError("无效或损坏的 ZIP 文件，请重新导出试卷包") from None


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
            "question_count,storage_key,exam_pdf,answer_pdf,assets_json,package_name,package_sha256,content_hash,source_content_hash,imported_by) "
            "VALUES(:title,:subject,:year,:exam_type,:description,:exam_date,:full_score,:question_count,"
            ":storage_key,:exam_pdf,:answer_pdf,:assets_json,:package_name,:package_sha256,:content_hash,:source_content_hash,:imported_by)", values)
        paper_id = cursor.lastrowid
        for item in questions:
            q = item["data"]
            cursor = db.execute(
                "INSERT INTO system_bank_questions(paper_id,source_key,ordinal,question_no,stem,answer,"
                "question_json,difficulty,difficulty_source,search_text) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (paper_id, q["key"], item["ordinal"], q["source_no"], q["stem"], q["answer"], _json(q),
                 item["difficulty"], item["difficulty_source"], item["search_text"]))
            db.executemany("INSERT INTO system_bank_question_tags(question_id,part_key,tag,category) VALUES(?,?,?,?)",
                           [(cursor.lastrowid, *tag) for tag in item["tag_rows"]])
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
    return dict(row) if row else None


def _question_view(row):
    item = dict(row)
    item["data"] = json.loads(item["question_json"])
    for part in walk_parts(item["data"]):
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
    item["index_code"] = f"SBQ-{item['id']:06d}"
    item["tags"] = sorted({tag for part in walk_parts(item["data"]) for tag in part.get("tags") or []})
    return item


def get_question(db, question_id):
    row = db.execute("SELECT * FROM system_bank_questions WHERE id=?", (question_id,)).fetchone()
    return _question_view(row) if row else None


def _check_edit_version(paper, expected_version):
    if not isinstance(expected_version, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_version):
        raise PackageError("缺少有效的编辑版本，请重新打开编辑页面")
    if paper is None or paper["content_hash"] != expected_version:
        raise EditConflict("试卷已被其他人修改，请重新载入最新内容后再保存；本次修改尚未写入")


def ensure_editable(paper):
    if paper.get("workflow_status") in ("parse_queued", "parsing", "generation_queued", "generating"):
        raise EditConflict("题库后台任务正在处理，请等待停留点或任务完成后再编辑")
    if paper["question_count"] == 0:
        raise EditConflict("试卷尚未完成解构，请先完成题目识别")


def _editable_questions(db, paper_id):
    rows = db.execute("SELECT * FROM system_bank_questions WHERE paper_id=? ORDER BY ordinal", (paper_id,)).fetchall()
    categories = {(row["question_id"], row["part_key"], row["tag"]): row["category"] for row in db.execute(
        "SELECT t.* FROM system_bank_question_tags t JOIN system_bank_questions q ON q.id=t.question_id WHERE q.paper_id=?",
        (paper_id,))}
    data = []
    for row in rows:
        question = json.loads(row["question_json"])
        for part in walk_parts(question):
            part["tags"] = [{"tag": tag, "category": categories.get((row["id"], part["key"], tag), "")}
                            for tag in part.get("tags") or []]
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
    return _paginate(db, sql, params, order="year DESC,created_at DESC,id DESC", page=page, per_page=per_page,
                     select="id,title,subject,year,exam_type,description,question_count,exam_date,created_at,source_type,workflow_status")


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
