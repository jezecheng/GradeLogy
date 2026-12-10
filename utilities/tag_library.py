"""Semantic, candidate-constrained normalization for exam knowledge/method tags."""
from __future__ import annotations

import difflib
import json
import re
import unicodedata

from utilities import llm
from utilities.prompt_registry import get_prompt_text


_TOKEN = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+", re.I)


def normalize_label(value: str) -> str:
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(ch for ch in value if ch.isalnum())


def _similarity(left: str, right: str) -> float:
    a, b = normalize_label(left), normalize_label(right)
    if not a or not b:
        return 0.0
    seq = difflib.SequenceMatcher(None, a, b).ratio()
    ta, tb = set(_TOKEN.findall(a)), set(_TOKEN.findall(b))
    token = len(ta & tb) / max(1, len(ta | tb))
    grams_a = {a[i:i + 2] for i in range(max(1, len(a) - 1))}
    grams_b = {b[i:i + 2] for i in range(max(1, len(b) - 1))}
    grams = len(grams_a & grams_b) / max(1, len(grams_a | grams_b))
    return max(seq, token, grams)


def _catalog(db, category: str, subject: str):
    rows = db.execute("SELECT id,tag,category,ref_count FROM tags ORDER BY ref_count DESC,id").fetchall()
    aliases = db.execute("SELECT alias,tag_id,category,subject FROM tag_aliases ORDER BY alias").fetchall()
    alias_rows = {}
    for row in aliases:
        subject_ok = not row["subject"] or not subject or row["subject"] == subject
        if subject_ok and (not row["category"] or row["category"] == category):
            alias_rows.setdefault(normalize_label(row["alias"]), []).append(row["tag_id"])
    candidates = []
    method_categories = {"method", "方法论", "解题方法"}
    for row in rows:
        stored_category = (row["category"] or "").strip().casefold()
        if category == "method" and stored_category and stored_category not in method_categories:
            continue
        if category == "knowledge" and stored_category in method_categories:
            continue
        candidates.append({"id": int(row["id"]), "label": row["tag"],
                           "category": category,
                           "ref_count": int(row["ref_count"] or 0)})
    by_id = {item["id"]: item for item in candidates}
    return candidates, alias_rows, by_id


def _candidate_list(label, candidates, alias_rows, by_id, *, limit=24):
    normalized = normalize_label(label)
    exact = next((item for item in candidates if normalize_label(item["label"]) == normalized), None)
    if exact:
        return [exact], "exact"
    alias_ids = alias_rows.get(normalized, [])
    if len(alias_ids) == 1 and alias_ids[0] in by_id:
        return [by_id[alias_ids[0]]], "alias"
    ranked = sorted(candidates,
                    key=lambda item: (_similarity(label, item["label"]), item["ref_count"]),
                    reverse=True)
    lexical = [item for item in ranked if _similarity(label, item["label"]) >= 0.12][:limit]
    # For small, subject-agnostic libraries, let the semantic judge inspect all entries.
    if len(candidates) <= limit:
        lexical = ranked
    seen = {item["id"] for item in lexical}
    for tag_id in alias_ids:
        if tag_id in by_id and tag_id not in seen:
            lexical.insert(0, by_id[tag_id])
            seen.add(tag_id)
    return lexical[:limit], "candidate"


def resolve_tags(db, tags, method_tags, subject, endpoint, *, usage_hook=None):
    """Canonicalize generated labels without letting the model invent a library ID.

    Exact text and unique aliases are deterministic. Remaining labels are sent as
    a bounded set of proposals and candidate IDs to the shared AI connection. A
    model failure is safe: keep the proposed text and highlight it as new.
    """
    catalogs = {}
    proposals = []
    decisions = []
    for category, values in (("knowledge", tags), ("method", method_tags)):
        candidates, alias_rows, by_id = _catalog(db, category, subject)
        catalogs[category] = (candidates, alias_rows, by_id)
        seen = set()
        for index, raw in enumerate(values or []):
            label = str(raw or "").strip()
            normalized = normalize_label(label)
            if not label or normalized in seen:
                continue
            seen.add(normalized)
            options, match_kind = _candidate_list(label, candidates, alias_rows, by_id)
            proposal_key = f"{category}:{index}"
            if match_kind in ("exact", "alias") and options:
                target = options[0]
                decisions.append({"key": proposal_key, "category": category, "raw": label,
                                  "label": target["label"], "tag_id": target["id"],
                                  "status": "matched", "confidence": 100,
                                  "reason": "规范标签精确匹配" if match_kind == "exact" else "已登记别名匹配",
                                  "candidates": []})
            elif options:
                proposals.append({"proposal_key": proposal_key, "category": category,
                                  "label": label, "candidates": options})
                decisions.append({"key": proposal_key, "category": category, "raw": label,
                                  "label": label, "tag_id": None, "status": "new",
                                  "confidence": None, "reason": "等待语义归一；不确定时保留为新标签",
                                  "candidates": [{"id": item["id"], "label": item["label"]}
                                                 for item in options[:6]]})
            else:
                decisions.append({"key": proposal_key, "category": category, "raw": label,
                                  "label": label, "tag_id": None, "status": "new",
                                  "confidence": None, "reason": "标签库没有候选项", "candidates": []})

    if proposals and all(endpoint):
        payload = [{"proposal_key": item["proposal_key"], "category": item["category"],
                    "proposed_label": item["label"], "subject": subject,
                    "candidates": [{"id": c["id"], "label": c["label"], "category": c["category"],
                                    "ref_count": c["ref_count"]} for c in item["candidates"]]}
                   for item in proposals]
        try:
            reply, finish, error = llm.chat(
                *endpoint,
                [{"type": "text", "text": get_prompt_text("exam.generation.knowledge_tag_match")},
                 {"type": "text", "text": json.dumps({"subject": subject, "proposals": payload},
                                                       ensure_ascii=False)}],
                max_tokens=4096, timeout=90, retries=1, usage_hook=usage_hook,
                stage="exam_tag_semantic_match")
            parsed = llm.extract_json(reply) if not error and finish != "length" else None
            returned = parsed.get("matches") if isinstance(parsed, dict) else None
            if isinstance(returned, list):
                proposal_by_key = {item["proposal_key"]: item for item in proposals}
                decisions_by_key = {item["key"]: item for item in decisions}
                for match in returned:
                    if not isinstance(match, dict):
                        continue
                    key = match.get("proposal_key")
                    proposal = proposal_by_key.get(key)
                    decision = decisions_by_key.get(key)
                    if not proposal or not decision:
                        continue
                    try:
                        confidence = int(match.get("confidence"))
                    except (TypeError, ValueError):
                        confidence = 0
                    allowed = {item["id"]: item for item in proposal["candidates"]}
                    tag_id = match.get("canonical_id")
                    if (match.get("decision") == "reuse" and type(tag_id) is int
                            and tag_id in allowed and 85 <= confidence <= 100):
                        target = allowed[tag_id]
                        decision.update(label=target["label"], tag_id=target["id"],
                                        status="matched", confidence=confidence,
                                        reason=str(match.get("reason") or "语义等价").strip()[:240])
                    else:
                        # Related/ambiguous concepts are not merged. Keep visible as a new proposal.
                        decision.update(status="new", confidence=max(0, min(confidence, 100)),
                                        reason=str(match.get("reason") or "语义不等价或置信度不足；保留新标签").strip()[:240])
        except Exception:
            # Tag matching must never silently lose the generated label or fail an otherwise valid draft.
            pass

    by_category = {category: {} for category in ("knowledge", "method")}
    for decision in decisions:
        by_category[decision["category"]][decision["raw"]] = decision["label"]
    canonical_tags = [by_category["knowledge"].get(str(value).strip(), str(value).strip())
                      for value in (tags or [])]
    canonical_methods = [by_category["method"].get(str(value).strip(), str(value).strip())
                         for value in (method_tags or [])]
    return canonical_tags, canonical_methods, decisions
