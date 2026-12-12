"""Teacher review workflow for AI-proposed English canonical-tag mappings.

All operations are additive. Raw system-bank tags and question JSON are never
rewritten by publishing a catalog, syncing assignments, or reviewing a proposal.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3

from utilities import llm, system_bank as bank
from utilities.english_tag_catalog import (
    normalize_label, validate_catalog)
from utilities.prompt_registry import render_prompt_text


PROMPT_ID = "system_bank.english_tag_suggest_v1"
MAX_AI_BATCH = 12
DIMENSIONS = {"question_format", "concept", "method", "collocation", "misconception"}
METHOD_CATEGORIES = {"method", "方法论", "解题方法"}


class TagReviewError(ValueError):
    """A safe, user-displayable validation error in the review workflow."""


def _timestamp():
    return datetime.now(timezone.utc).isoformat(sep=" ", timespec="seconds")


def _rows(db, sql, params=()):
    cursor = db.execute(sql, params)
    columns = [item[0] for item in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _dict_row(db, sql, params=()):
    rows = _rows(db, sql, params)
    return rows[0] if rows else None


def _aliases(catalog):
    result = list(catalog.get("aliases") or [])
    for dimension, definition in catalog["dimensions"].items():
        for item in definition["items"]:
            for alias in item.get("aliases") or []:
                result.append({"alias": alias, "target_id": item["id"],
                               "dimension": dimension})
    return result


def publish_approved_catalog(db, catalog, reviewer_id):
    """Install one user-approved immutable catalog version; never map raw tags."""
    validate_catalog(catalog)
    if catalog.get("status") != "approved":
        raise TagReviewError("只能发布已批准的英语标签目录版本")
    reviewer = _dict_row(db, "SELECT role,active FROM users WHERE id=?", (reviewer_id,))
    if not reviewer or not reviewer["active"] or reviewer["role"] not in ("admin", "teacher"):
        raise TagReviewError("只有启用的教师或管理员可以发布目录")

    subject, version = catalog["subject"], catalog["version"]
    canonical_payload = json.dumps(catalog, ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":"))
    digest = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()
    timestamp = _timestamp()
    entries = [{"dimension": dimension, **item}
               for dimension, spec in catalog["dimensions"].items()
               for item in spec["items"]]
    aliases = _aliases(catalog)
    savepoint = "publish_english_tag_catalog"
    db.execute(f"SAVEPOINT {savepoint}")
    try:
        current = _dict_row(db,
            "SELECT catalog_sha256,status FROM canonical_tag_catalog_versions "
            "WHERE subject=? AND version=?", (subject, version))
        if current and current["catalog_sha256"] and current["catalog_sha256"] != digest:
            raise TagReviewError("此目录版本已存在不同内容；请提升目录版本号，不能覆盖历史版本")
        if current and current["status"] == "retired":
            raise TagReviewError("已退役的目录版本不能重新发布")
        if current:
            db.execute("UPDATE canonical_tag_catalog_versions SET catalog_sha256=?,status='approved',"
                       "approved_by=?,approved_at=? WHERE subject=? AND version=?",
                       (digest, reviewer_id, timestamp, subject, version))
        else:
            db.execute("""INSERT INTO canonical_tag_catalog_versions
                (subject,version,catalog_sha256,status,created_by,approved_by,approved_at)
                VALUES(?,?,?,'approved',?,?,?)""",
                (subject, version, digest, reviewer_id, reviewer_id, timestamp))

        for item in entries:
            values = (item["canonical_id"] if "canonical_id" in item else item["id"],
                      subject, item["dimension"], item["label"], item.get("parent_id"),
                      int(bool(item.get("score_eligible", False)))
                      if item["dimension"] == "concept" else 0,
                      item.get("description", ""), version)
            canonical_id, _, dimension, label, parent_id, score_eligible, definition, _ = values
            existing = _dict_row(db,
                "SELECT dimension,label,parent_id,score_eligible,definition,status "
                "FROM canonical_tag_entries WHERE canonical_id=? AND subject=? "
                "AND catalog_version=?", (canonical_id, subject, version))
            expected = (dimension, label, parent_id, score_eligible, definition)
            if existing:
                actual = (existing["dimension"], existing["label"], existing["parent_id"],
                          existing["score_eligible"], existing["definition"])
                if actual != expected:
                    raise TagReviewError(f"目录条目 {canonical_id} 与数据库历史内容不一致")
                if existing["status"] != "approved":
                    db.execute("UPDATE canonical_tag_entries SET status='approved',"
                               "updated_at=CURRENT_TIMESTAMP WHERE canonical_id=? AND subject=? "
                               "AND catalog_version=?", (canonical_id, subject, version))
            else:
                db.execute("""INSERT INTO canonical_tag_entries
                    (canonical_id,subject,dimension,label,parent_id,score_eligible,definition,
                     catalog_version,status)
                    VALUES(?,?,?,?,?,?,?,?,'approved')""", values)

        for alias in aliases:
            alias_text = str(alias["alias"]).strip()
            if not alias_text:
                continue
            canonical_id = alias["target_id"]
            dimension = alias["dimension"]
            normalized = normalize_label(alias_text)
            existing = _dict_row(db,
                "SELECT id,canonical_id FROM canonical_tag_aliases WHERE subject=? "
                "AND dimension=? AND normalized_alias=? AND status='approved'",
                (subject, dimension, normalized))
            if existing:
                if existing["canonical_id"] != canonical_id:
                    raise TagReviewError(f"已批准 alias {alias_text} 指向不同概念，拒绝覆盖")
                continue
            db.execute("""INSERT INTO canonical_tag_aliases
                (subject,dimension,alias,normalized_alias,canonical_id,catalog_version,status,
                 evidence,created_by,reviewer_id,reviewed_at)
                VALUES(?,?,?,?,?,?,'approved',?,?,?,?)""",
                (subject, dimension, alias_text, normalized, canonical_id, version,
                 "来源于用户批准的目录版本", reviewer_id, reviewer_id, timestamp))
        db.execute(f"RELEASE {savepoint}")
    except BaseException:
        db.execute(f"ROLLBACK TO {savepoint}")
        db.execute(f"RELEASE {savepoint}")
        raise
    return {"subject": subject, "version": version, "catalog_sha256": digest,
            "entry_count": len(entries), "alias_count": len(aliases),
            "already_installed": bool(current and current["status"] == "approved")}


def sync_english_assignments(db, catalog_version):
    """Copy raw English tag links into pending review rows; never mutate source tags."""
    catalog = _dict_row(db,
        "SELECT status FROM canonical_tag_catalog_versions WHERE subject='英语' AND version=?",
        (catalog_version,))
    if not catalog or catalog["status"] != "approved":
        raise TagReviewError("请先发布已批准的英语标签目录")
    source_rows = _rows(db, """
        SELECT p.subject,p.content_hash AS source_revision,q.id AS question_id,q.source_key,
               t.part_key,t.tag AS raw_tag,t.category AS raw_category
        FROM system_bank_question_tags t
        JOIN system_bank_questions q ON q.id=t.question_id
        JOIN system_bank_papers p ON p.id=q.paper_id
        WHERE p.subject='英语' AND p.workflow_status='ready' AND TRIM(t.tag)<>''
        ORDER BY p.title,q.ordinal,t.part_key,t.tag
    """)
    inserted = 0
    db.execute("SAVEPOINT sync_english_raw_tags")
    try:
        for row in source_rows:
            category = (row["raw_category"] or "").strip().casefold()
            if category in DIMENSIONS:
                role = category
            elif category in METHOD_CATEGORIES:
                role = "method"
            else:
                # Legacy blank/knowledge labels remain suggestions until reviewed;
                # this default is only a queue slot, not a canonical assignment.
                role = "concept"
            cursor = db.execute("""INSERT OR IGNORE INTO system_bank_canonical_tag_assignments
                (subject,question_id,source_key,part_key,raw_tag,raw_category,tag_role,
                 canonical_id,catalog_version,source_revision,state)
                VALUES(?,?,?,?,?,?,?,NULL,?,?,'pending_review')""",
                (row["subject"], row["question_id"], row["source_key"], row["part_key"],
                 row["raw_tag"], row["raw_category"] or "", role, catalog_version,
                 row["source_revision"]))
            inserted += cursor.rowcount
        db.execute(f"RELEASE sync_english_raw_tags")
    except BaseException:
        db.execute("ROLLBACK TO sync_english_raw_tags")
        db.execute("RELEASE sync_english_raw_tags")
        raise
    return {"source_assignment_count": len(source_rows), "inserted_count": inserted,
            "existing_count": len(source_rows) - inserted}


def next_unsuggested_assignment_ids(db, catalog_version, limit=MAX_AI_BATCH):
    limit=min(MAX_AI_BATCH,max(1,int(limit or MAX_AI_BATCH)))
    return [row[0] for row in db.execute("""SELECT a.id
        FROM system_bank_canonical_tag_assignments a
        JOIN system_bank_questions q ON q.id=a.question_id
        JOIN system_bank_papers p ON p.id=q.paper_id
        WHERE a.subject='英语' AND a.catalog_version=? AND a.state='pending_review'
          AND a.source_revision=p.content_hash
          AND NOT EXISTS(SELECT 1 FROM system_bank_canonical_tag_suggestions s
                         WHERE s.assignment_id=a.id AND s.status IN ('pending','accepted'))
        ORDER BY CASE a.raw_tag WHEN '词形转换' THEN 0 WHEN '词性转换' THEN 1 ELSE 2 END,
                 a.id LIMIT ?""",(catalog_version,limit))]


def queue_stats(db, *, catalog_version="en-tag-catalog-v1"):
    counts = {row["state"]: row["count"] for row in db.execute(
        "SELECT state,COUNT(*) AS count FROM system_bank_canonical_tag_assignments "
        "WHERE subject='英语' AND catalog_version=? GROUP BY state", (catalog_version,))}
    suggestions = {row["status"]: row["count"] for row in db.execute(
        "SELECT s.status,COUNT(*) AS count FROM system_bank_canonical_tag_suggestions s "
        "JOIN system_bank_canonical_tag_assignments a ON a.id=s.assignment_id "
        "WHERE a.subject='英语' AND a.catalog_version=? GROUP BY s.status", (catalog_version,))}
    installed = db.execute("""SELECT status,catalog_sha256 FROM canonical_tag_catalog_versions
        WHERE subject='英语' AND version=?""", (catalog_version,)).fetchone()
    return {"catalog_installed": bool(installed and installed["status"] == "approved"),
            "catalog_status": installed["status"] if installed else "not_installed",
            "assignment_counts": counts,"suggestion_counts": suggestions,
            "catalog_version": catalog_version}


def _part_context(db, assignment):
    question = _dict_row(db,
        "SELECT question_json FROM system_bank_questions WHERE id=?", (assignment["question_id"],))
    if not question:
        return {"source_part_found": False,"target_part": {},"mother_context": {"role":"reference_only","parts":[]}}
    try:
        root = json.loads(question["question_json"])
    except (TypeError, json.JSONDecodeError):
        root = {}
    found = []
    def walk(part, ancestors=()):
        if not isinstance(part, dict):
            return
        if str(part.get("key") or "") == str(assignment["part_key"]):
            found.append((part, ancestors))
        for child in part.get("subquestions") or []:
            walk(child, (*ancestors, part))
    walk(root)
    if not found:
        return {"source_part_found": False,"target_part": {},"mother_context": {"role":"reference_only","parts":[]}}
    part, ancestors = found[0]
    reference_parts = [{
        "part_key": str(parent.get("key") or ""),
        "stem": str(parent.get("stem") or parent.get("hint") or "").strip()[:2000],
        "answer": str(parent.get("answer") or "").strip()[:1000],
        "solution": str(parent.get("solution") or "").strip()[:1500],
        "role": "reference_only",
    } for parent in ancestors]
    same_part_tags = _rows(db,
        "SELECT tag,category FROM system_bank_question_tags WHERE question_id=? AND part_key=? "
        "ORDER BY tag", (assignment["question_id"], assignment["part_key"]))
    return {
        "source_part_found": True,
        "target_part": {
            "part_key": str(part.get("key") or ""),
            "source_no": str(part.get("source_no") or part.get("no") or ""),
            "stem": str(part.get("stem") or "").strip()[:6000],
            "answer": str(part.get("answer") or "").strip()[:3000],
            "solution": str(part.get("solution") or "").strip()[:3000],
            "tags": bank.tag_names(part.get("tags")),
            "method_tags": bank.tag_names(part.get("method_tags")),
            "same_part_raw_tags": same_part_tags,
        },
        "mother_context": {
            "role": "reference_only", "parts": reference_parts,
            "stem": "\n".join(item["stem"] for item in reference_parts),
            "tags": [], "method_tags": [],
        },
    }


def list_review_queue(db, *, state="pending_review", query="", page=1, per_page=20,
                      catalog_version="en-tag-catalog-v1"):
    allowed_states = {"pending_review", "approved", "rejected", "unmapped"}
    state = state if state in allowed_states else "pending_review"
    page = max(1, int(page or 1))
    per_page = min(50, max(1, int(per_page or 20)))
    clauses = ["a.subject='英语'", "a.catalog_version=?", "a.state=?"]
    params = [catalog_version, state]
    query = str(query or "").strip()[:120]
    if query:
        clauses.append("(instr(lower(a.raw_tag),lower(?))>0 OR instr(lower(p.title),lower(?))>0 "
                       "OR instr(lower(q.question_no),lower(?))>0 OR instr(lower(a.part_key),lower(?))>0)")
        params.extend([query] * 4)
    where = " AND ".join(clauses)
    total = db.execute("""SELECT COUNT(*) FROM system_bank_canonical_tag_assignments a
        JOIN system_bank_questions q ON q.id=a.question_id
        JOIN system_bank_papers p ON p.id=q.paper_id WHERE """ + where, params).fetchone()[0]
    rows = _rows(db, """SELECT a.*,q.question_no,p.title AS paper_title,p.year,p.exam_type,
                               p.content_hash AS current_revision,q.question_json
        FROM system_bank_canonical_tag_assignments a
        JOIN system_bank_questions q ON q.id=a.question_id
        JOIN system_bank_papers p ON p.id=q.paper_id WHERE """ + where +
        " ORDER BY CASE a.raw_tag WHEN '词形转换' THEN 0 WHEN '词性转换' THEN 1 ELSE 2 END,"
        "p.title,q.ordinal,a.part_key,a.raw_tag LIMIT ? OFFSET ?",
        (*params, per_page, (page - 1) * per_page))
    items=[]
    for row in rows:
        context = _part_context(db,row)
        row.update(context)
        row["source_current"] = row["source_revision"] == row["current_revision"]
        row["suggestions"] = _rows(db, """SELECT s.*,COALESCE(e.label,s.candidate_label) AS display_label
            FROM system_bank_canonical_tag_suggestions s
            LEFT JOIN canonical_tag_entries e ON e.canonical_id=s.candidate_id
                AND e.subject=s.subject AND e.dimension=s.candidate_dimension
                AND e.catalog_version=s.catalog_version
            WHERE s.assignment_id=? AND s.status IN ('pending','accepted')
            ORDER BY s.confidence DESC,s.id""", (row["id"],))
        items.append(row)
    return {"items":items,"total":total,"page":page,"per_page":per_page,
            "pages":max(1,(total+per_page-1)//per_page),"state":state,"query":query}


def _normalized_evidence(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _load_ai_context(db, assignment_id, catalog_version):
    assignment=_dict_row(db, """SELECT a.*,p.title AS paper_title,p.year,p.exam_type,
        p.content_hash AS current_revision,q.question_json,q.question_no
        FROM system_bank_canonical_tag_assignments a
        JOIN system_bank_questions q ON q.id=a.question_id
        JOIN system_bank_papers p ON p.id=q.paper_id WHERE a.id=?""", (assignment_id,))
    if not assignment or assignment["subject"]!="英语" or assignment["state"]!="pending_review":
        raise TagReviewError(f"映射条目 {assignment_id} 不存在或当前不可审核")
    if assignment["catalog_version"]!=catalog_version:
        raise TagReviewError(f"映射条目 {assignment_id} 属于另一个目录版本")
    if assignment["source_revision"]!=assignment["current_revision"]:
        raise TagReviewError(f"题目 {assignment['source_key']} 已更新，请先重新同步待审核标签")
    context=_part_context(db,assignment)
    if not context["source_part_found"]:
        raise TagReviewError(f"题目 {assignment['source_key']} 已找不到小问 {assignment['part_key']}")
    reference=context["mother_context"]
    selected=context["target_part"]
    assignment_payload={
        "assignment_id":assignment_id,
        "source":{"paper_title":assignment["paper_title"],"year":assignment["year"],
                  "exam_type":assignment["exam_type"],"source_key":assignment["source_key"],
                  "part_key":assignment["part_key"],"source_revision":assignment["source_revision"]},
        "raw_assignment":{"tag":assignment["raw_tag"],"category":assignment["raw_category"],
                           "current_placeholder_role":assignment["tag_role"]},
        "selected_parts":[{k:selected[k] for k in (
            "part_key","source_no","stem","answer","solution","tags","method_tags","same_part_raw_tags")}],
        "mother_context":reference,
    }
    return assignment_payload


def generate_candidate_suggestions(db, assignment_ids, *, catalog_version, endpoint,
                                   generated_by, usage_hook=None):
    assignment_ids=list(dict.fromkeys(int(item) for item in assignment_ids))
    if not assignment_ids or len(assignment_ids)>MAX_AI_BATCH:
        raise TagReviewError(f"每次最多为 {MAX_AI_BATCH} 条待审映射生成候选")
    catalog_row=_dict_row(db, "SELECT status FROM canonical_tag_catalog_versions "
                          "WHERE subject='英语' AND version=?",(catalog_version,))
    if not catalog_row or catalog_row["status"]!="approved":
        raise TagReviewError("请先发布已批准的英语标签目录")
    catalog_candidates=_rows(db, """SELECT canonical_id,dimension,label,parent_id,
        score_eligible,definition FROM canonical_tag_entries
        WHERE subject='英语' AND catalog_version=? AND status='approved'
        ORDER BY dimension,label""",(catalog_version,))
    if not catalog_candidates:
        raise TagReviewError("批准目录没有可用候选条目")
    entry_by_id={item["canonical_id"]:item for item in catalog_candidates}
    assignments=[_load_ai_context(db,aid,catalog_version) for aid in assignment_ids]
    prompt=render_prompt_text(
        PROMPT_ID,
        catalog=json.dumps(catalog_candidates,ensure_ascii=False),
        assignments=json.dumps(assignments,ensure_ascii=False))
    api_url,api_key,model=endpoint
    reply,finish,error=llm.chat(api_url,api_key,model,[{"type":"text","text":prompt}],
        max_tokens=8192,timeout=120,retries=1,usage_hook=usage_hook,
        stage="english_tag_mapping_suggestions")
    if error:
        raise TagReviewError(f"AI 候选生成失败：{error}")
    if finish=="length":
        raise TagReviewError("AI 候选输出被截断，请减少本批小问后重试")
    data=llm.extract_json(reply)
    results=data.get("items") if isinstance(data,dict) else None
    if not isinstance(results,list):
        raise TagReviewError("AI 未返回有效的候选列表")
    result_by_id={}
    for result in results:
        if not isinstance(result,dict) or type(result.get("assignment_id")) is not int:
            raise TagReviewError("AI 返回了无效的 assignment_id")
        assignment_id=result["assignment_id"]
        if assignment_id not in assignment_ids or assignment_id in result_by_id:
            raise TagReviewError("AI 返回了本批以外或重复的 assignment_id")
        result_by_id[assignment_id]=result
    if set(result_by_id)!=set(assignment_ids):
        raise TagReviewError("AI 候选缺少本批部分映射项；未保存部分结果")

    validated=[]
    for assignment in assignments:
        assignment_id=assignment["assignment_id"]
        result=result_by_id[assignment_id]
        target=assignment["selected_parts"][0]
        direct_text=_normalized_evidence(" ".join(
            (target.get("stem") or "",target.get("answer") or "",target.get("solution") or "")))
        proposals=result.get("suggestions") or []
        if not isinstance(proposals,list) or len(proposals)>3:
            raise TagReviewError(f"AI 对映射 {assignment_id} 返回了无效候选数")
        clean=[]; seen=set()
        for proposal in proposals:
            if not isinstance(proposal,dict):
                raise TagReviewError(f"AI 对映射 {assignment_id} 的候选格式无效")
            candidate_id=proposal.get("canonical_id")
            entry=entry_by_id.get(candidate_id)
            dimension=proposal.get("dimension")
            if not entry or dimension!=entry["dimension"]:
                raise TagReviewError(f"AI 对映射 {assignment_id} 引用了候选目录外 ID")
            if candidate_id in seen:
                continue
            seen.add(candidate_id)
            try:
                confidence=float(proposal.get("confidence"))
            except (TypeError,ValueError):
                raise TagReviewError(f"AI 对映射 {assignment_id} 的 confidence 无效")
            if not 0<=confidence<=1:
                raise TagReviewError(f"AI 对映射 {assignment_id} 的 confidence 越界")
            evidence=_normalized_evidence(proposal.get("evidence_quote"))
            if not evidence or evidence not in direct_text:
                raise TagReviewError(f"AI 对映射 {assignment_id} 的证据不在所选小问文本中")
            clean.append({"suggestion_kind":"candidate","candidate_id":candidate_id,
                "candidate_dimension":dimension,"candidate_label":entry["label"],
                "confidence":confidence,"evidence_quote":evidence,
                "rationale":str(proposal.get("rationale") or "").strip()[:500]})
        new_concept=result.get("new_concept_proposal")
        if new_concept is not None:
            if not isinstance(new_concept,dict):
                raise TagReviewError(f"AI 对映射 {assignment_id} 的新概念提案无效")
            dimension=new_concept.get("dimension") or "concept"
            label=str(new_concept.get("label") or "").strip()[:120]
            evidence=_normalized_evidence(new_concept.get("evidence_quote"))
            if dimension not in DIMENSIONS or not label or not evidence or evidence not in direct_text:
                raise TagReviewError(f"AI 对映射 {assignment_id} 的新概念提案缺少有效证据")
            try:
                confidence=float(new_concept.get("confidence"))
            except (TypeError,ValueError):
                raise TagReviewError(f"AI 对映射 {assignment_id} 的提案 confidence 无效")
            if not 0<=confidence<=1:
                raise TagReviewError(f"AI 对映射 {assignment_id} 的提案 confidence 越界")
            clean.append({"suggestion_kind":"new_concept","candidate_id":None,
                "candidate_dimension":dimension,"candidate_label":label,
                "confidence":confidence,"evidence_quote":evidence,
                "rationale":str(new_concept.get("reason") or "").strip()[:500]})
        if not clean:
            reason=str(result.get("no_match_reason") or "目录中没有充分匹配的已批准候选").strip()[:500]
            clean.append({"suggestion_kind":"no_match","candidate_id":None,
                "candidate_dimension":"concept","candidate_label":"",
                "confidence":None,"evidence_quote":"","rationale":reason})
        validated.append((assignment_id,clean))

    batch_timestamp=_timestamp()
    db.execute("SAVEPOINT store_english_tag_suggestions")
    try:
        for assignment_id,suggestions in validated:
            db.execute("UPDATE system_bank_canonical_tag_suggestions SET status='superseded' "
                "WHERE assignment_id=? AND status='pending'",(assignment_id,))
            assignment_version=catalog_version
            for proposal in suggestions:
                db.execute("""INSERT INTO system_bank_canonical_tag_suggestions
                    (assignment_id,subject,catalog_version,suggestion_kind,candidate_id,
                     candidate_dimension,candidate_label,confidence,evidence_quote,rationale,
                     model,prompt_version,status,generated_by,created_at)
                    VALUES(?, '英语',?,?,?,?,?,?,?,?,?,?, 'pending',?,?)""",
                    (assignment_id,assignment_version,proposal["suggestion_kind"],
                     proposal["candidate_id"],proposal["candidate_dimension"],
                     proposal["candidate_label"],proposal["confidence"],
                     proposal["evidence_quote"],proposal["rationale"],model,PROMPT_ID,
                     generated_by,batch_timestamp))
        db.execute("RELEASE store_english_tag_suggestions")
    except BaseException:
        db.execute("ROLLBACK TO store_english_tag_suggestions")
        db.execute("RELEASE store_english_tag_suggestions")
        raise
    return {"assignment_count":len(validated),
            "suggestion_count":sum(len(items) for _,items in validated),"model":model}


def record_teacher_decision(db, *, assignment_id, reviewer_id, action,
                            suggestion_id=None, note=""):
    """Record a teacher decision; only accepting an approved candidate assigns an ID."""
    if action not in {"approve", "reject", "unmapped", "propose_new"}:
        raise TagReviewError("审核操作无效")
    reviewer=_dict_row(db,"SELECT role,active FROM users WHERE id=?",(reviewer_id,))
    if not reviewer or not reviewer["active"] or reviewer["role"] not in ("admin","teacher"):
        raise TagReviewError("只有启用的教师或管理员可以审核标签映射")
    assignment=_dict_row(db,"""SELECT a.*,p.content_hash AS current_revision
        FROM system_bank_canonical_tag_assignments a
        JOIN system_bank_questions q ON q.id=a.question_id
        JOIN system_bank_papers p ON p.id=q.paper_id WHERE a.id=?""",(assignment_id,))
    if not assignment or assignment["subject"]!="英语":
        raise TagReviewError("映射条目不存在")
    if assignment["state"]!="pending_review":
        raise TagReviewError("该映射已处理；刷新页面查看最新状态")
    if assignment["source_revision"]!=assignment["current_revision"]:
        raise TagReviewError("题目版本已变化；请重新同步待审核标签")
    timestamp=_timestamp()
    note=str(note or "").strip()[:1000]
    savepoint="review_english_tag_assignment"
    db.execute(f"SAVEPOINT {savepoint}")
    try:
        suggestion=None
        if action!="unmapped":
            suggestion=_dict_row(db,"""SELECT * FROM system_bank_canonical_tag_suggestions
                WHERE id=? AND assignment_id=? AND status='pending'""",(suggestion_id,assignment_id))
            if not suggestion:
                raise TagReviewError("AI 候选已处理或不存在，请刷新页面")
        if action=="approve":
            if suggestion["suggestion_kind"]!="candidate" or not suggestion["candidate_id"]:
                raise TagReviewError("该项是新增概念提案/无匹配结果，不能直接作为现有概念批准")
            entry=_dict_row(db,"""SELECT e.status,e.dimension,v.status AS version_status
                FROM canonical_tag_entries e JOIN canonical_tag_catalog_versions v
                  ON v.subject=e.subject AND v.version=e.catalog_version
                WHERE e.canonical_id=? AND e.subject=? AND e.dimension=? AND e.catalog_version=?""",
                (suggestion["candidate_id"],assignment["subject"],
                 suggestion["candidate_dimension"],assignment["catalog_version"]))
            if not entry or entry["status"]!="approved" or entry["version_status"]!="approved":
                raise TagReviewError("候选目录项当前未批准，不能用于学生 Lift")
            context=_part_context(db,assignment)
            target=context.get("target_part") or {}
            source_text=_normalized_evidence(" ".join((target.get("stem") or "",
                target.get("answer") or "",target.get("solution") or "")))
            evidence=_normalized_evidence(suggestion["evidence_quote"])
            if not evidence or evidence not in source_text:
                raise TagReviewError("AI 候选的证据不在当前小问题干/答案/解析中，不能批准")
            db.execute("""UPDATE system_bank_canonical_tag_assignments SET
                canonical_id=?,tag_role=?,confidence=?,evidence_quote=?,state='approved',
                reviewer_id=?,reviewed_at=?,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                (suggestion["candidate_id"],suggestion["candidate_dimension"],
                 suggestion["confidence"],evidence,reviewer_id,timestamp,assignment_id))
            db.execute("""UPDATE system_bank_canonical_tag_suggestions SET status='accepted',
                reviewer_id=?,reviewed_at=? WHERE id=?""",(reviewer_id,timestamp,suggestion_id))
            db.execute("""UPDATE system_bank_canonical_tag_suggestions SET status='superseded',
                reviewer_id=?,reviewed_at=? WHERE assignment_id=? AND id<>? AND status='pending'""",
                (reviewer_id,timestamp,assignment_id,suggestion_id))
            target_id,target_dimension,evidence_quote=(suggestion["candidate_id"],
                suggestion["candidate_dimension"],evidence)
        elif action=="reject":
            if suggestion["suggestion_kind"]=="no_match":
                raise TagReviewError("没有匹配候选；请标记为未映射或生成其它候选")
            db.execute("""UPDATE system_bank_canonical_tag_suggestions SET status='rejected',
                reviewer_id=?,reviewed_at=? WHERE id=?""",(reviewer_id,timestamp,suggestion_id))
            target_id,target_dimension,evidence_quote=(suggestion["candidate_id"],
                suggestion["candidate_dimension"],suggestion["evidence_quote"])
        elif action=="propose_new":
            if suggestion["suggestion_kind"]!="new_concept":
                raise TagReviewError("所选 AI 项不是新增目录概念提案")
            db.execute("""UPDATE system_bank_canonical_tag_suggestions SET status='accepted',
                reviewer_id=?,reviewed_at=? WHERE id=?""",(reviewer_id,timestamp,suggestion_id))
            target_id,target_dimension,evidence_quote=(None,suggestion["candidate_dimension"],
                suggestion["evidence_quote"])
        else:
            db.execute("""UPDATE system_bank_canonical_tag_assignments SET state='unmapped',
                reviewer_id=?,reviewed_at=?,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                (reviewer_id,timestamp,assignment_id))
            db.execute("""UPDATE system_bank_canonical_tag_suggestions SET status='superseded',
                reviewer_id=?,reviewed_at=? WHERE assignment_id=? AND status='pending'""",
                (reviewer_id,timestamp,assignment_id))
            target_id,target_dimension,evidence_quote=(None,"","")
        db.execute("""INSERT INTO canonical_tag_assignment_reviews
            (assignment_id,suggestion_id,reviewer_id,decision,target_id,target_dimension,
             evidence_quote,note)
            VALUES(?,?,?,?,?,?,?,?)""",
            (assignment_id,suggestion_id,reviewer_id,action,target_id,target_dimension,
             evidence_quote,note))
        db.execute(f"RELEASE {savepoint}")
    except BaseException:
        db.execute(f"ROLLBACK TO {savepoint}")
        db.execute(f"RELEASE {savepoint}")
        raise
    return {"assignment_id":assignment_id,"action":action,"canonical_id":target_id,
            "tag_role":target_dimension}
