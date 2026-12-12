"""Versioned English tag directory and read-only legacy-mapping preview."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import unicodedata


CATALOG_PATH = (Path(__file__).resolve().parents[1]
                / "catalogs" / "english" / "tag-catalog-v1.json")
AMBIGUOUS_STATUS = "needs_human_review"


def normalize_label(value):
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(char for char in value if char.isalnum())


def validate_catalog(catalog):
    if not isinstance(catalog, dict) or catalog.get("schema") != "english-tag-catalog":
        raise ValueError("英语标签目录缺少有效 schema")
    if not catalog.get("version") or catalog.get("subject") != "英语":
        raise ValueError("英语标签目录必须声明版本和英语学科")
    dimensions = catalog.get("dimensions")
    if not isinstance(dimensions, dict) or not dimensions:
        raise ValueError("英语标签目录 dimensions 必须是非空对象")

    entries, normalized_labels = {}, defaultdict(list)
    for dimension, definition in dimensions.items():
        if not isinstance(definition, dict) or not isinstance(definition.get("items"), list):
            raise ValueError(f"维度 {dimension} 的 items 格式无效")
        if dimension in {"question_format", "method"} and definition.get("lift_eligible"):
            raise ValueError(f"{dimension} 不能参与个人 Lift")
        for item in definition["items"]:
            if not isinstance(item, dict):
                raise ValueError(f"维度 {dimension} 含无效条目")
            item_id, label = item.get("id"), item.get("label")
            if not isinstance(item_id, str) or not item_id.strip() or not isinstance(label, str) or not label.strip():
                raise ValueError(f"维度 {dimension} 的条目必须包含 id 和 label")
            if item_id in entries:
                raise ValueError(f"英语标签目录 ID 重复：{item_id}")
            item_aliases = item.get("aliases", [])
            if not isinstance(item_aliases, list):
                raise ValueError(f"{item_id} 的 aliases 必须是列表")
            entries[item_id] = {"dimension": dimension, **item}
            normalized_labels[normalize_label(label)].append(item_id)
            for alias in item_aliases:
                if not isinstance(alias, str) or not alias.strip():
                    raise ValueError(f"{item_id} 含空别名")
                normalized_labels[normalize_label(alias)].append(item_id)

    concepts = {item_id: item for item_id, item in entries.items()
                if item["dimension"] == "concept"}
    for item_id, item in concepts.items():
        if not isinstance(item.get("score_eligible"), bool):
            raise ValueError(f"concept 必须明确声明 score_eligible：{item_id}")
        parent_id = item.get("parent_id")
        if parent_id and parent_id not in concepts:
            raise ValueError(f"{item_id} 的父 concept 不存在：{parent_id}")
        if item.get("score_eligible") and any(
                child.get("parent_id") == item_id for child in concepts.values()):
            raise ValueError(f"父 concept 不能参与 Lift：{item_id}")

    aliases = catalog.get("aliases", [])
    if not isinstance(aliases, list):
        raise ValueError("aliases 必须是列表")
    for alias in aliases:
        if (not isinstance(alias, dict) or not isinstance(alias.get("alias"), str)
                or not alias["alias"].strip() or alias.get("target_id") not in entries):
            raise ValueError("每个已审核 alias 必须指向目录中存在的条目")
        if alias.get("dimension") != entries[alias["target_id"]]["dimension"]:
            raise ValueError("alias 不能跨目录维度映射")
        normalized_labels[normalize_label(alias["alias"])].append(alias["target_id"])
    ambiguous_labels = {normalize_label(rule.get("raw_label"))
                        for rule in catalog.get("ambiguous_raw_labels", [])
                        if isinstance(rule, dict)}
    if ambiguous_labels & set(normalized_labels):
        raise ValueError("歧义原始标签不能注册为全局 alias")

    for item_id_list in normalized_labels.values():
        if len(set(item_id_list)) > 1:
            raise ValueError("标签或 alias 在目录中发生跨 ID 冲突")
    for rule in catalog.get("ambiguous_raw_labels", []):
        if not isinstance(rule, dict) or not rule.get("raw_label") or rule.get("auto_assign") is not False:
            raise ValueError("歧义原始标签必须显式禁止自动映射")
        for target in rule.get("candidate_targets") or []:
            entry = entries.get(target.get("id"))
            if not entry or entry["dimension"] != target.get("dimension"):
                raise ValueError(f"歧义标签引用不存在的候选：{target}")
    policy = catalog.get("migration_policy") or {}
    if policy.get("preserve_raw_assignments") is not True:
        raise ValueError("迁移预览必须保留所有原始标签赋值")
    if policy.get("matching") != "exact-label-only; no fuzzy or semantic auto-merge":
        raise ValueError("迁移目录禁止模糊或语义自动合并")
    if any(policy.get(field) is not False for field in (
            "write_assignments", "write_aliases", "unreviewed_assignments_eligible_for_lift")):
        raise ValueError("未审核映射不得写库或参与个人 Lift")
    return catalog


def load_catalog(path=CATALOG_PATH):
    try:
        catalog = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取英语标签目录：{exc}") from exc
    return validate_catalog(catalog)


def _dict_rows(db, sql, params=()):
    cursor = db.execute(sql, params)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _walk_with_ancestors(root):
    def walk(part, ancestors=()):
        yield part, ancestors
        for child in part.get("subquestions") or []:
            yield from walk(child, (*ancestors, part))
    yield from walk(root)


def _excerpt(value, limit=400):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _candidate_targets(raw_label, stored_category, catalog, entries_by_id):
    normalized = normalize_label(raw_label)
    for rule in catalog.get("ambiguous_raw_labels", []):
        if normalize_label(rule["raw_label"]) == normalized:
            return list(rule["candidate_targets"]), AMBIGUOUS_STATUS, rule["reason"]

    exact_ids = []
    for dimension in catalog["dimensions"].values():
        for item in dimension["items"]:
            if normalize_label(item["label"]) == normalized or any(
                    normalize_label(alias) == normalized for alias in item.get("aliases", [])):
                exact_ids.append(item["id"])
    for alias in catalog.get("aliases", []):
        if normalize_label(alias["alias"]) == normalized:
            exact_ids.append(alias["target_id"])
    exact_ids = list(dict.fromkeys(exact_ids))
    if len(exact_ids) == 1:
        item_id = exact_ids[0]
        return [{"dimension": entries_by_id[item_id]["dimension"], "id": item_id}], \
            "exact_label_review", "字面精确候选；仍需人工确认题目证据与适用范围。"
    if stored_category and stored_category.strip().casefold() in {"method", "方法论", "解题方法"}:
        return [], "method_review", "来源 category 表示方法类；需确认其是否符合英语 method 目录。"
    return [], "no_candidate", "目录中没有安全的精确映射；保留原标签并由审核者提出候选。"


def build_migration_preview(db, catalog=None, *, subject="英语"):
    """Build an occurrence-level preview using SELECT only; never updates tags or aliases."""
    catalog = validate_catalog(catalog or load_catalog())
    if subject != catalog["subject"]:
        raise ValueError("本目录仅适用于英语题库")
    entries_by_id = {
        item["id"]: {"dimension": dimension, **item}
        for dimension, definition in catalog["dimensions"].items()
        for item in definition["items"]
    }
    rows = _dict_rows(db, """
        SELECT p.id AS paper_id,p.title AS paper_title,p.year,p.exam_type,
               q.id AS question_id,q.source_key,q.question_json,
               t.part_key,t.tag AS raw_tag,t.category AS stored_category
        FROM system_bank_question_tags t
        JOIN system_bank_questions q ON q.id=t.question_id
        JOIN system_bank_papers p ON p.id=q.paper_id
        WHERE p.subject=? AND p.workflow_status='ready' AND TRIM(t.tag)<>''
        ORDER BY t.tag,p.year,p.title,q.ordinal,t.part_key
    """, (subject,))

    occurrences, grouped = [], defaultdict(list)
    for row in rows:
        try:
            root = json.loads(row["question_json"])
        except (TypeError, json.JSONDecodeError):
            root = {}
        if not isinstance(root, dict):
            root = {}
        parts = [(part, ancestors) for part, ancestors in _walk_with_ancestors(root)
                 if str(part.get("key") or "") == str(row["part_key"] or "")]
        part, ancestors = parts[0] if parts else ({}, ())
        candidate_targets, status, reason = _candidate_targets(
            row["raw_tag"], row["stored_category"] or "", catalog, entries_by_id)
        if not parts:
            status = "source_part_missing"
            reason = "题库标签引用的小问 key 在当前 question_json 中不存在；禁止自动迁移。"
        ancestor_context = [
            {"key": str(parent.get("key") or ""),
             "no": str(parent.get("no") or parent.get("source_no") or ""),
             "title": _excerpt(parent.get("title") or parent.get("hint"), 160),
             "stem": _excerpt(parent.get("stem"), 240)}
            for parent in ancestors
        ]
        occurrence = {
            "raw_tag": row["raw_tag"],
            "stored_category": row["stored_category"] or "",
            "status": status,
            "candidate_targets": candidate_targets,
            "reason": reason,
            "paper_id": row["paper_id"],
            "paper_title": row["paper_title"],
            "year": row["year"],
            "exam_type": row["exam_type"],
            "question_id": row["question_id"],
            "source_key": row["source_key"],
            "part_key": row["part_key"],
            "source_part_found": bool(parts),
            "question_no": str(part.get("source_no") or part.get("no") or ""),
            "part_kind": ("parent" if part.get("subquestions") else "leaf") if parts else "unknown",
            "ancestor_context": ancestor_context,
            "stem_excerpt": _excerpt(part.get("stem")),
            "answer_excerpt": _excerpt(part.get("answer"), 240),
        }
        occurrences.append(occurrence)
        grouped[occurrence["raw_tag"]].append(occurrence)

    summary = []
    for raw_tag, items in sorted(grouped.items(), key=lambda pair: (-len(pair[1]), pair[0])):
        categories = Counter(item["stored_category"] or "(empty)" for item in items)
        statuses = Counter(item["status"] for item in items)
        candidates = {
            (target["dimension"], target["id"]): target
            for item in items for target in item["candidate_targets"]
        }
        summary.append({
            "raw_tag": raw_tag,
            "occurrence_count": len(items),
            "question_count": len({(item["paper_id"], item["question_id"]) for item in items}),
            "part_count": len({(item["paper_id"], item["question_id"], item["part_key"])
                                for item in items}),
            "stored_categories": dict(sorted(categories.items())),
            "review_status_counts": dict(sorted(statuses.items())),
            "candidate_targets": [candidates[key] for key in sorted(candidates)],
            "examples": items[:5],
        })
    return {
        "catalog_version": catalog["version"],
        "subject": subject,
        "read_only": True,
        "auto_assignment_count": 0,
        "source_scope": "ready system-bank questions only; no student records",
        "total_assignments": len(occurrences),
        "distinct_raw_labels": len(grouped),
        "summary": summary,
        "occurrences": occurrences,
    }


CSV_FIELDS = (
    "raw_tag", "stored_category", "status", "candidate_targets_json", "reason",
    "paper_title", "year", "exam_type", "source_key", "part_key", "question_no",
    "source_part_found", "part_kind", "ancestor_context", "stem_excerpt", "answer_excerpt",
    "reviewer_1_decision", "reviewer_1_target_id", "reviewer_1_note",
    "reviewer_2_decision", "reviewer_2_target_id", "reviewer_2_note",
    "adjudicated_decision", "adjudicated_target_id", "adjudication_note",
)


def occurrence_csv_row(item):
    return {
        **{key: item.get(key, "") for key in CSV_FIELDS if key not in {
            "candidate_targets_json", "ancestor_context"}},
        "candidate_targets_json": json.dumps(item.get("candidate_targets") or [], ensure_ascii=False),
        "ancestor_context": json.dumps(item.get("ancestor_context") or [], ensure_ascii=False),
    }
