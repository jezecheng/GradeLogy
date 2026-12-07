"""系统题库只读查重：给管理员提供核对候选，不合并、不删除、不调用 AI。"""
import hashlib
import json
import re
import unicodedata
from collections import defaultdict

from . import ai_marks, system_bank as bank

REASONS = {
    "package": "原始资料包摘要相同",
    "pdf": "原试卷 PDF 摘要相同（题目范围可能不同）",
    "material": "当前/原始结构化资料摘要相同",
    "questions": "题干、小问结构及已登记配图内容一致（忽略答案、标签与题号）",
    "title": "同学科、年份、考试性质下卷名相同（可能是不同版本）",
}
PLACEHOLDERS = {"(未提取到题干)", "(未提取到母题题干)", "(未提取到小问题干)",
                "（未提取到题干）", "（未提取到母题题干）", "（未提取到小问题干）",
                "暂无题干", "题干为图片", "—"}


def _text(value):
    # 不 casefold、去除运算符或使用 NFKC：X/x、\Gamma/\gamma、x²/x2 含不同含义。
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", value)).strip() if isinstance(value, str) else ""


def _digest(value):
    return value.lower() if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value) else ""


def _assets(paper):
    raw = json.loads(paper["assets_json"] or "[]")
    if not isinstance(raw, list):
        raise ValueError("附件清单不是列表")
    hashes = {asset["name"]: _digest(asset.get("sha256")) for asset in raw
              if isinstance(asset, dict) and isinstance(asset.get("name"), str)}
    return hashes


def _question_signature(question, hashes):
    count, has_content = 0, False

    def walk(part, depth):
        nonlocal count, has_content
        count += 1
        if not isinstance(part, dict) or depth > bank.MAX_DEPTH or count > bank.MAX_PARTS:
            raise ValueError("题目结构无效")
        stem = _text(part.get("stem"))
        refs = []
        for field in ("stem_images", "stem_image"):
            value = part.get(field) or []
            value = [value] if isinstance(value, str) else value
            if not isinstance(value, list) or any(not isinstance(ref, str) for ref in value):
                raise ValueError("题干附图引用无效")
            refs.extend(value)
        images = []
        for ref in dict.fromkeys(refs):
            digest = hashes.get(ref)
            if not digest:
                raise ValueError("题干附图缺少可比对的摘要")
            images.append(digest)
        children = part.get("subquestions") or []
        if not isinstance(children, list):
            raise ValueError("小问结构无效")
        has_content |= bool(images) or bool(stem and stem not in PLACEHOLDERS)
        return (stem, tuple(sorted(images)), tuple(walk(child, depth + 1) for child in children))

    signature = walk(question, 1)
    return signature, has_content


def find_duplicate_papers(db, target_ids=None):
    """全库建立索引；定向扫描也与全库比较，只显示含目标卷的候选组。

    同一 PDF 可能对应不同学科分卷，因此 PDF/资料包比对限定在同学科。
    题干和同名比对进一步限定年份与考试性质；它们不代表答案或版本完全相同。
    """
    papers = {row["id"]: dict(row) for row in db.execute(
        "SELECT id,title,subject,year,exam_type,question_count,source_type,package_name,"
        "package_sha256,content_hash,source_content_hash,exam_pdf,assets_json,ai_marks,"
        "created_at,updated_at,workflow_status FROM system_bank_papers ORDER BY id")}
    targets = set(papers) if target_ids is None else set(target_ids)
    buckets = {reason: defaultdict(set) for reason in REASONS}
    signatures = defaultdict(list)
    warnings = {}
    for pid, paper in papers.items():
        paper.update(complete_questions=0, completeness_issues=[], _seen_questions=0,
                     ai_marks=ai_marks.normalize(paper["ai_marks"]),
                     busy=paper["workflow_status"] in bank.BUSY_WORKFLOW_STATES,
                     review_count=0, student_count=0)
        subject = _text(paper["subject"])
        classification = (subject, paper["year"], _text(paper["exam_type"]))
        package_hash = _digest(paper["package_sha256"])
        if package_hash:
            buckets["package"][(subject, paper["source_type"], package_hash)].add(pid)
        for digest in {_digest(paper["content_hash"]), _digest(paper["source_content_hash"])} - {""}:
            buckets["material"][(subject, digest)].add(pid)
        title = _text(paper["title"]).casefold()
        if title:
            buckets["title"][(classification, title)].add(pid)
        try:
            hashes = _assets(paper)
        except (TypeError, ValueError):
            hashes = {}
            warnings[pid] = "附件清单无效，未按 PDF/配图摘要比对"
        paper["_hashes"] = hashes
        digest = hashes.get(paper["exam_pdf"])
        if digest:
            buckets["pdf"][(subject, digest)].add(pid)

    for row in db.execute("SELECT paper_id,question_json,ai_marks FROM system_bank_questions ORDER BY paper_id,ordinal"):
        pid = row["paper_id"]
        if pid not in papers:
            continue
        paper = papers[pid]
        paper["_seen_questions"] += 1
        try:
            question = json.loads(row["question_json"])
            bank._decorate_question_metadata(question, row["ai_marks"])
            paper["complete_questions"] += int(question["is_complete"])
            paper["completeness_issues"] = list(dict.fromkeys([
                *paper["completeness_issues"], *question["completeness_issues"]]))
            paper["ai_marks"] = ai_marks.union(paper["ai_marks"], question["ai_marks"])
            signature, has_content = _question_signature(question, paper["_hashes"])
            signatures[pid].append((signature, has_content))
        except (TypeError, ValueError, KeyError, RecursionError, AttributeError):
            warnings[pid] = "部分题目或配图无法比对，未将不完整的题干指纹作为重复依据"

    for pid, paper in papers.items():
        if paper.pop("_seen_questions") != paper["question_count"]:
            warnings[pid] = "母题索引数量与试卷记录不一致，未使用题干指纹比对"
        parts = signatures[pid]
        if pid not in warnings and parts and any(has_content for _, has_content in parts):
            payload = bank._json([signature for signature, _ in parts])
            digest = hashlib.sha256(payload.encode()).hexdigest()
            classification = (_text(paper["subject"]), paper["year"], _text(paper["exam_type"]))
            buckets["questions"][(classification, digest)].add(pid)
        paper.pop("_hashes", None)
        paper.pop("assets_json", None)
        paper["is_complete"] = bool(paper["question_count"]) and paper["complete_questions"] == paper["question_count"]

    for row in db.execute(
            "SELECT q.paper_id,COUNT(*) AS reviews,COUNT(DISTINCT r.student_id) AS students "
            "FROM student_bank_question_reviews r JOIN system_bank_questions q ON q.id=r.question_id GROUP BY q.paper_id"):
        if row["paper_id"] in papers:
            papers[row["paper_id"]].update(review_count=row["reviews"], student_count=row["students"])

    # 以索引桶建立连通候选组，避免 N² 比对；每条依据保留其实际匹配成员。
    parents = {pid: pid for pid in papers}

    def root(pid):
        while parents[pid] != pid:
            parents[pid] = parents[parents[pid]]
            pid = parents[pid]
        return pid

    matches, seen_matches = [], set()
    for reason, indexed in buckets.items():
        for ids in indexed.values():
            if len(ids) < 2:
                continue
            ids = sorted(ids)
            for pid in ids[1:]:
                a, b = root(ids[0]), root(pid)
                parents[max(a, b)] = min(a, b)
            match_key = (reason, tuple(ids))
            if match_key not in seen_matches:
                seen_matches.add(match_key)
                matches.append({"kind": reason, "label": REASONS[reason], "paper_ids": ids})
    grouped = defaultdict(set)
    evidence = defaultdict(list)
    for match in matches:
        group_id = root(match["paper_ids"][0])
        grouped[group_id].update(match["paper_ids"])
        evidence[group_id].append(match)
    groups = [{"papers": [papers[pid] for pid in sorted(ids)], "matches": evidence[group_id],
               "title_only": all(match["kind"] == "title" for match in evidence[group_id])}
              for group_id, ids in grouped.items() if ids & targets]
    groups.sort(key=lambda group: max(paper["id"] for paper in group["papers"]), reverse=True)
    for group in groups:
        for paper in group["papers"]:
            paper["title_only_match"] = all(match["kind"] == "title" for match in group["matches"]
                                            if paper["id"] in match["paper_ids"])
            paper["comparison_warning"] = warnings.get(paper["id"], "")
    return {"groups": groups, "group_count": len(groups),
            "paper_count": len({paper["id"] for group in groups for paper in group["papers"]}),
            "compared_papers": len(papers),
            "warnings": [{"id": pid, "title": papers[pid]["title"], "message": message}
                         for pid, message in sorted(warnings.items())]}
