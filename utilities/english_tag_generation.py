"""Background, mother-level English grammar/sentence-structure tagging.

One model request contains one mother question and all eligible leaf parts.
Raw question-bank tags remain untouched; teachers deduplicate the generated
vocabulary by label and example, never approve every question individually.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import re

from utilities import llm
from utilities.english_tag_catalog import normalize_label
from utilities.prompt_registry import render_prompt_text


PROMPT_ID = "system_bank.english_tag_generate_batch_v1"
DIMENSIONS = {
    "grammar": "concept",
    "sentence_structure": "concept",
    "question_format": "question_format",
}
LISTENING_RE = re.compile(
    r"听力|听录音|听到的|听对话|听短文|听音频|听音|listening\s+(?:comprehension|section|test)|"
    r"listen\s+(?:and\s+(?:choose|complete|tick|match|fill|answer|write)|"
    r"to\s+(?:the\s+)?(?:recording|dialogue|passage|conversation|speaker))|"
    r"audio\s+(?:clip|recording)", re.IGNORECASE)
LISTENING_SECTION_RE = re.compile(
    r"听力|听音|listening\s+(?:comprehension|section|test)|"
    r"listen\s+and\s+(?:choose|complete|tick|match|fill|answer|write)",
    re.IGNORECASE)
WRITING_RE = re.compile(
    r"作文|书面表达|写作|写一段|写一篇|写邮件|写一封|撰写|写一则|英语写作|"
    r"writing\s+(?:task|section)|"
    r"write\s+(?:an?\s+)?(?:essay|composition|passage|email|letter|story|article|speech|"
    r"paragraph|summary|report|diary|blog\s+post)\b|"
    r"write\s+about\b|write\s+at\s+least\s+\d+\s+words",
    re.IGNORECASE,
)
WRITING_SECTION_RE = re.compile(
    r"作文|书面表达|写作|写一段|写一篇|写邮件|写一封|撰写|写一则|"
    r"writing\s+(?:task|section)|(?:^|\n)\s*(?:part\s+)?(?:[ivxlcdm]+\.?\s*)?composition\b|"
    r"(?:^|\n)\s*(?:part\s+)?(?:[ivxlcdm]+\.?\s*)?writing\b", re.IGNORECASE)


class TagGenerationError(ValueError):
    """Safe error surfaced to a teacher or persisted on the batch record."""


def _now():
    return datetime.now(timezone.utc).isoformat(sep=" ", timespec="seconds")


def _rows(db, sql, params=()):
    cursor = db.execute(sql, params)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _dict_row(db, sql, params=()):
    rows = _rows(db, sql, params)
    return rows[0] if rows else None


def _clean(value, limit=500):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _normalized_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _node_text(node):
    return " ".join(str(node.get(key) or "") for key in ("stem", "hint", "no", "source_no"))


def _children(node):
    return [child for child in (node.get("subquestions") or []) if isinstance(child, dict)]


def _eligible_leaf(node, ancestors, raw_tag_text=""):
    leaf_text = _node_text(node)
    ancestor_headings = " ".join(_node_text(item)[:400] for item in ancestors)
    if (LISTENING_RE.search(leaf_text) or LISTENING_RE.search(raw_tag_text)
            or LISTENING_SECTION_RE.search(ancestor_headings)):
        return "listening"
    if (WRITING_RE.search(leaf_text) or WRITING_RE.search(raw_tag_text)
            or WRITING_SECTION_RE.search(ancestor_headings)):
        return "writing"
    return ""


def _leaf_nodes(root):
    leaves = []

    def walk(node, ancestors=()):
        if not isinstance(node, dict):
            return
        children = _children(node)
        if not children:
            leaves.append((node, ancestors))
            return
        for child in children:
            walk(child, (*ancestors, node))

    walk(root)
    return leaves


def _source_rows(db):
    return _rows(db, """SELECT p.id AS paper_id,p.title AS paper_title,p.year,p.exam_type,
        p.content_hash AS source_revision,q.id AS question_id,q.source_key,q.question_no,
        q.question_json
        FROM system_bank_papers p JOIN system_bank_questions q ON q.paper_id=p.id
        WHERE p.subject='英语' AND p.workflow_status='ready'
        ORDER BY p.title,q.ordinal""")


def _existing_part_keys(db, catalog_version):
    return {(row[0], row[1], row[2]) for row in db.execute(
        "SELECT question_id,part_key,source_revision FROM english_generated_tag_parts "
        "WHERE subject='英语' AND catalog_version=?", (catalog_version,))}


def _raw_tags_by_question(db):
    result = {}
    for row in _rows(db, "SELECT question_id,part_key,tag,category FROM system_bank_question_tags "
                    "WHERE TRIM(tag)<>'' ORDER BY question_id,part_key,tag"):
        result.setdefault((row["question_id"], row["part_key"]), []).append({
            "tag": row["tag"], "category": row["category"] or ""})
    return result


def collect_pending_mothers(db, catalog_version):
    """Return one request unit per mother with only its unprocessed eligible leaves."""
    version = _dict_row(db, "SELECT status FROM canonical_tag_catalog_versions "
                        "WHERE subject='英语' AND version=?", (catalog_version,))
    if not version or version["status"] != "approved":
        raise TagGenerationError("请先发布已批准的英语标签目录")
    existing = _existing_part_keys(db, catalog_version)
    raw_tags = _raw_tags_by_question(db)
    mothers = []
    skipped = {"listening": 0, "writing": 0, "no_text": 0, "already_done": 0}

    for source in _source_rows(db):
        try:
            root = json.loads(source["question_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(root, dict):
            continue
        parts = []
        for node, ancestors in _leaf_nodes(root):
            part_key = _clean(node.get("key"), 200)
            if not part_key:
                continue
            revision_key = (source["question_id"], part_key, source["source_revision"])
            if revision_key in existing:
                skipped["already_done"] += 1
                continue
            part_raw_tags = raw_tags.get((source["question_id"], part_key), [])
            raw_label_text = " ".join(str(tag.get("tag") or "") for tag in part_raw_tags)
            reason = _eligible_leaf(node, ancestors, raw_label_text)
            if reason:
                skipped[reason] += 1
                continue
            stem = _clean(node.get("stem"), 1800)
            answer = _clean(node.get("answer"), 900)
            solution = _clean(node.get("solution"), 1200)
            if not any((stem, answer, solution)):
                skipped["no_text"] += 1
                continue
            local_context = []
            for parent in ancestors[1:][-2:]:
                parent_stem = _clean(parent.get("stem") or parent.get("hint"), 600)
                if parent_stem:
                    local_context.append({"role": "reference_only", "stem": parent_stem})
            part_ref = f"{source['question_id']}:{part_key}"
            parts.append({
                "part_ref": part_ref,
                "question_id": source["question_id"],
                "source_key": source["source_key"],
                "part_key": part_key,
                "source_revision": source["source_revision"],
                "paper_title": source["paper_title"],
                "year": source["year"],
                "exam_type": source["exam_type"],
                "question_no": source["question_no"],
                "stem": stem,
                "answer": answer,
                "solution": solution,
                "raw_tags": part_raw_tags,
                "local_context": {"role": "reference_only", "parts": local_context},
            })
        if parts:
            root_stem = _clean(root.get("stem") or root.get("hint"), 1200)
            mothers.append({
                "question_id": source["question_id"],
                "source_key": source["source_key"],
                "paper_title": source["paper_title"],
                "source_revision": source["source_revision"],
                "mother_context": {"role":"reference_only",
                    "parts":[{"role":"reference_only","stem":root_stem}] if root_stem else []},
                "parts": parts,
            })
    return mothers, skipped


def generation_stats(db, catalog_version="en-tag-catalog-v1"):
    installed = _dict_row(db,"SELECT status FROM canonical_tag_catalog_versions "
        "WHERE subject='英语' AND version=?",(catalog_version,))
    if installed and installed["status"]=="approved":
        mothers, skipped = collect_pending_mothers(db, catalog_version)
    else:
        mothers=[]
        skipped={"listening":0,"writing":0,"no_text":0,"already_done":0}
    pending_parts = sum(len(mother["parts"]) for mother in mothers)
    generated_tags = db.execute("SELECT COUNT(*) FROM english_generated_tags "
        "WHERE subject='英语' AND catalog_version=?", (catalog_version,)).fetchone()[0]
    pending_dedup = db.execute("SELECT COUNT(*) FROM english_generated_tags "
        "WHERE subject='英语' AND catalog_version=? AND dedup_status='pending_dedup'",
        (catalog_version,)).fetchone()[0]
    latest = _dict_row(db, "SELECT * FROM english_tag_generation_batches "
        "WHERE subject='英语' AND catalog_version=? ORDER BY id DESC LIMIT 1", (catalog_version,))
    return {"catalog_version": catalog_version,
            "catalog_installed":bool(installed and installed["status"]=="approved"),
            "pending_parts": pending_parts,
            "pending_mothers": len(mothers), "skipped": skipped,
            "generated_tags": generated_tags, "pending_dedup": pending_dedup,
            "latest_batch": latest}


def create_generation_batch(db, *, catalog_version, model, created_by):
    active=_dict_row(db,"SELECT id FROM english_tag_generation_batches WHERE subject='英语' "
        "AND catalog_version=? AND status IN ('queued','running') ORDER BY id DESC LIMIT 1",
        (catalog_version,))
    if active:
        raise TagGenerationError(f"英语批量标签任务 #{active['id']} 正在后台运行，请稍后查看进度")
    mothers, skipped = collect_pending_mothers(db, catalog_version)
    total = sum(len(mother["parts"]) for mother in mothers)
    if not total:
        raise TagGenerationError("没有尚未生成标签的可处理英语小问（听力和作文已跳过）")
    cursor = db.execute("""INSERT INTO english_tag_generation_batches
        (subject,catalog_version,status,model,prompt_version,created_by,total_parts,
         skipped_listening,skipped_writing)
        VALUES('英语',?, 'queued',?,?,?, ?,?,?)""",
        (catalog_version, model, PROMPT_ID, created_by, total,
         skipped["listening"], skipped["writing"]))
    return cursor.lastrowid, {"total_parts": total,"mother_count": len(mothers),
        "skipped_listening": skipped["listening"],"skipped_writing": skipped["writing"]}


def _approved_catalog_candidates(db, catalog_version):
    rows = _rows(db, """SELECT canonical_id,dimension,label,definition,parent_id
        FROM canonical_tag_entries WHERE subject='英语' AND catalog_version=? AND status='approved'
        ORDER BY dimension,label""", (catalog_version,))
    by_dimension = {}
    for row in rows:
        by_dimension.setdefault(row["dimension"], {})[normalize_label(row["label"])] = row
    for row in _rows(db,"""SELECT a.alias,e.canonical_id,e.dimension,e.label,e.definition
        FROM canonical_tag_aliases a JOIN canonical_tag_entries e
          ON e.canonical_id=a.canonical_id AND e.subject=a.subject
         AND e.dimension=a.dimension AND e.catalog_version=a.catalog_version
        WHERE a.subject='英语' AND a.catalog_version=? AND a.status='approved'
          AND e.status='approved'""",(catalog_version,)):
        by_dimension.setdefault(row["dimension"],{}).setdefault(
            normalize_label(row["alias"]),row)
    compact = [{"id": row["canonical_id"], "dimension": row["dimension"],
                "label": row["label"], "definition": row["definition"][:180]}
               for row in rows]
    return compact, by_dimension


def _field_value(item, name, direct_text):
    value = item.get(name)
    if value is None or value == "":
        return None
    if not isinstance(value, dict):
        raise TagGenerationError(f"AI 的 {name} 必须是对象或 null")
    label = _clean(value.get("label"), 100)
    evidence = _clean(value.get("evidence_quote"), 220)
    definition = _clean(value.get("definition"), 240)
    try:
        confidence = float(value.get("confidence"))
    except (TypeError, ValueError):
        raise TagGenerationError(f"AI 的 {name}.confidence 无效")
    if not math.isfinite(confidence) or confidence < 0 or confidence > 1:
        raise TagGenerationError(f"AI 的 {name}.confidence 越界")
    if not label or not evidence:
        return None
    if _normalized_text(evidence) not in _normalized_text(direct_text):
        return None
    return {"label": label, "normalized_label": normalize_label(label),
            "definition": definition, "confidence": confidence,
            "evidence_quote": evidence}


def _validate_mother_output(reply, mother, canonical_by_dimension):
    data = llm.extract_json(reply)
    items = data.get("items") if isinstance(data, dict) else None
    expected = {part["part_ref"]: part for part in mother["parts"]}
    if not isinstance(items, list) or len(items) != len(expected):
        raise TagGenerationError("AI 输出的小问数量与母题输入不一致")
    results = {}
    for item in items:
        if not isinstance(item, dict):
            raise TagGenerationError("AI 返回了无效的小问标签对象")
        part_ref = item.get("part_ref")
        if part_ref not in expected or part_ref in results:
            raise TagGenerationError("AI 返回了输入以外或重复的 part_ref")
        direct_text = " ".join((expected[part_ref]["stem"], expected[part_ref]["answer"],
                                 expected[part_ref]["solution"]))
        generated = []
        for field, dimension in (("grammar_focus", "grammar"),
                                 ("sentence_structure", "sentence_structure"),
                                 ("question_format", "question_format")):
            value = _field_value(item, field, direct_text)
            if not value:
                continue
            canonical_dimension = DIMENSIONS[dimension]
            canonical = canonical_by_dimension.get(canonical_dimension, {}).get(
                value["normalized_label"])
            generated.append({**value,"dimension":dimension,
                "canonical_id":canonical["canonical_id"] if canonical else None,
                "canonical_dimension":canonical_dimension if canonical else ""})
        results[part_ref] = {
            "grammar_focus": _clean((item.get("grammar_focus") or {}).get("label"), 160)
                if isinstance(item.get("grammar_focus"), dict) else "",
            "sentence_structure": _clean((item.get("sentence_structure") or {}).get("label"), 220)
                if isinstance(item.get("sentence_structure"), dict) else "",
            "question_format": _clean((item.get("question_format") or {}).get("label"), 120)
                if isinstance(item.get("question_format"), dict) else "",
            "tags": generated,
        }
    if set(results) != set(expected):
        raise TagGenerationError("AI 输出遗漏了母题中的小问")
    return results


def _store_mother(db, mother, results, *, batch_id, catalog_version, model, created_by):
    generated_count = 0
    timestamp = _now()
    savepoint = "store_english_generated_mother"
    db.execute(f"SAVEPOINT {savepoint}")
    try:
        for part in mother["parts"]:
            result = results[part["part_ref"]]
            cursor = db.execute("""INSERT OR IGNORE INTO english_generated_tag_parts
                (subject,question_id,source_key,part_key,source_revision,catalog_version,batch_id,
                 grammar_focus,sentence_structure,question_format,model,prompt_version,created_by,
                 created_at)
                VALUES('英语',?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (part["question_id"],part["source_key"],part["part_key"],
                 part["source_revision"],catalog_version,batch_id,result["grammar_focus"],
                 result["sentence_structure"],result["question_format"],model,PROMPT_ID,
                 created_by,timestamp))
            row = _dict_row(db, "SELECT id FROM english_generated_tag_parts WHERE question_id=? "
                "AND part_key=? AND source_revision=? AND catalog_version=?",
                (part["question_id"],part["part_key"],part["source_revision"],catalog_version))
            if not row:
                raise TagGenerationError("保存小问分析记录失败")
            analysis_id = row["id"]
            for tag in result["tags"]:
                db.execute("""INSERT OR IGNORE INTO english_generated_tags
                    (subject,catalog_version,dimension,label,normalized_label,definition,
                     canonical_id,canonical_dimension)
                    VALUES('英语',?,?,?,?,?,?,?)""",
                    (catalog_version,tag["dimension"],tag["label"],tag["normalized_label"],
                     tag["definition"],tag["canonical_id"],tag["canonical_dimension"]))
                tag_row = _dict_row(db, "SELECT id,canonical_id FROM english_generated_tags "
                    "WHERE subject='英语' AND catalog_version=? AND dimension=? AND normalized_label=?",
                    (catalog_version,tag["dimension"],tag["normalized_label"]))
                if tag_row["canonical_id"] and tag["canonical_id"] and \
                        tag_row["canonical_id"] != tag["canonical_id"]:
                    raise TagGenerationError("同一生成标签碰到冲突 canonical ID")
                db.execute("""INSERT OR IGNORE INTO english_generated_tag_assignments
                    (part_analysis_id,tag_id,confidence,evidence_quote,rationale,created_at)
                    VALUES(?,?,?,?,?,?)""",
                    (analysis_id,tag_row["id"],tag["confidence"],tag["evidence_quote"],
                     tag["definition"],timestamp))
                generated_count += db.execute("SELECT changes()").fetchone()[0]
        db.execute(f"RELEASE {savepoint}")
    except BaseException:
        db.execute(f"ROLLBACK TO {savepoint}")
        db.execute(f"RELEASE {savepoint}")
        raise
    return generated_count


def _generate_one_mother(db, mother, *, catalog_version, endpoint, batch_id,
                         generated_by, usage_hook):
    catalog, canonical_by_dimension = _approved_catalog_candidates(db,catalog_version)
    prompt_parts = {
        "mother_context": mother["mother_context"],
        "items": [{key:part[key] for key in (
            "part_ref","question_no","stem","answer","solution","raw_tags","local_context")}
            for part in mother["parts"]],
    }
    prompt = render_prompt_text(PROMPT_ID,
        catalog=json.dumps(catalog,ensure_ascii=False,separators=(",",":")),
        parts=json.dumps(prompt_parts,ensure_ascii=False,separators=(",",":")))
    api_url,api_key,model = endpoint
    reply,finish,error = llm.chat(api_url,api_key,model,[{"type":"text","text":prompt}],
        max_tokens=8192,timeout=120,retries=1,usage_hook=usage_hook,
        stage="english_bulk_tag_mother")
    if error:
        raise TagGenerationError(f"AI 调用失败：{error}")
    if finish == "length":
        raise TagGenerationError("该母题输出被截断；已保留其它母题结果，需后续重试")
    results = _validate_mother_output(reply,mother,canonical_by_dimension)
    count = _store_mother(db,mother,results,batch_id=batch_id,
        catalog_version=catalog_version,model=model,created_by=generated_by)
    return count


def run_generation_batch(db, batch_id, *, endpoint, usage_hook=None, progress=None):
    batch = _dict_row(db,"SELECT * FROM english_tag_generation_batches WHERE id=?",(batch_id,))
    if not batch or batch["status"] not in {"queued","running"}:
        raise TagGenerationError("标签生成批次不存在或已处理")
    catalog_version = batch["catalog_version"]
    model = endpoint[2]
    mothers,skipped = collect_pending_mothers(db,catalog_version)
    total_parts = sum(len(m["parts"]) for m in mothers)
    db.execute("""UPDATE english_tag_generation_batches SET status='running',model=?,
        total_parts=?,skipped_listening=?,skipped_writing=?,started_at=? WHERE id=?""",
        (model,total_parts,skipped["listening"],skipped["writing"],_now(),batch_id))
    db.commit()
    done_parts = 0
    assignment_count = 0
    failures = []
    for index,mother in enumerate(mothers,1):
        try:
            count = _generate_one_mother(db,mother,catalog_version=catalog_version,
                endpoint=endpoint,batch_id=batch_id,generated_by=batch["created_by"],
                usage_hook=usage_hook)
            db.commit()
            done_parts += len(mother["parts"])
            assignment_count += count
        except Exception as exc:  # continue other mother questions; failed units are retryable
            db.rollback()
            failures.append(f"{mother['paper_title']} {mother['source_key']}: {str(exc)[:180]}")
        db.execute("""UPDATE english_tag_generation_batches SET processed_parts=?,
            generated_assignments=?,failed_mothers=?,error=? WHERE id=?""",
            (done_parts,assignment_count,len(failures),"\n".join(failures[-20:]),batch_id))
        db.commit()
        if progress:
            progress(f"母题 {index}/{len(mothers)}：已生成 {done_parts}/{total_parts} 个小问标签；"
                     f"失败母题 {len(failures)}")

    status = "partial" if failures else "completed"
    error = "\n".join(failures[-20:])
    db.execute("UPDATE english_tag_generation_batches SET status=?,finished_at=?,error=? WHERE id=?",
               (status,_now(),error,batch_id))
    db.commit()
    return {"batch_id":batch_id,"status":status,"processed_parts":done_parts,
            "total_parts":total_parts,"generated_assignments":assignment_count,
            "failed_mothers":len(failures),"skipped_listening":skipped["listening"],
            "skipped_writing":skipped["writing"]}


def list_generated_labels(db, *, catalog_version="en-tag-catalog-v1", status="pending_dedup",
                          query="", page=1, per_page=30):
    allowed = {"pending_dedup","distinct","merged","rejected"}
    status = status if status in allowed else "pending_dedup"
    page = max(1,int(page or 1))
    per_page = min(60,max(1,int(per_page or 30)))
    query = _clean(query,120)
    where = "t.subject='英语' AND t.catalog_version=? AND t.dedup_status=?"
    params = [catalog_version,status]
    if query:
        where += " AND (instr(lower(t.label),lower(?))>0 OR instr(lower(t.definition),lower(?))>0)"
        params.extend((query,query))
    total = db.execute("SELECT COUNT(*) FROM english_generated_tags t WHERE " + where,params).fetchone()[0]
    labels = _rows(db,"""SELECT t.*,COUNT(DISTINCT a.part_analysis_id) AS part_count
        FROM english_generated_tags t
        LEFT JOIN english_generated_tag_assignments a ON a.tag_id=t.id
        LEFT JOIN english_generated_tag_parts p ON p.id=a.part_analysis_id
        LEFT JOIN system_bank_questions q ON q.id=p.question_id
        LEFT JOIN system_bank_papers paper ON paper.id=q.paper_id
        WHERE """ + where + " AND (p.id IS NULL OR p.source_revision=paper.content_hash) "
        "GROUP BY t.id ORDER BY part_count DESC,t.dimension,t.normalized_label LIMIT ? OFFSET ?",
        (*params,per_page,(page-1)*per_page))
    for tag in labels:
        tag["examples"] = _rows(db,"""SELECT p.grammar_focus,p.sentence_structure,p.question_format,
            a.confidence,a.evidence_quote,p.part_key,q.question_no,paper.title AS paper_title,
            q.question_json
            FROM english_generated_tag_assignments a
            JOIN english_generated_tag_parts p ON p.id=a.part_analysis_id
            JOIN system_bank_questions q ON q.id=p.question_id
            JOIN system_bank_papers paper ON paper.id=q.paper_id
            WHERE a.tag_id=? AND p.source_revision=paper.content_hash
            ORDER BY paper.title,q.ordinal LIMIT 3""",(tag["id"],))
        for example in tag["examples"]:
            source=_part_source_fields(example.pop("question_json"),example["part_key"])
            example.update(source)
    targets = _rows(db,"""SELECT t.id,t.label,t.dimension,COUNT(DISTINCT a.part_analysis_id) AS part_count
        FROM english_generated_tags t LEFT JOIN english_generated_tag_assignments a ON a.tag_id=t.id
        WHERE t.subject='英语' AND t.catalog_version=? AND t.dedup_status IN ('pending_dedup','distinct')
        GROUP BY t.id ORDER BY part_count DESC,t.label LIMIT 500""",(catalog_version,))
    return {"items":labels,"merge_targets":targets,"total":total,"page":page,
            "pages":max(1,(total+per_page-1)//per_page),"per_page":per_page,
            "status":status,"query":query}


def _part_source_fields(question_json, part_key):
    try:
        root=json.loads(question_json or "{}")
    except (TypeError,json.JSONDecodeError):
        return {"stem":"","answer":"","solution":""}
    found=[]
    def walk(node):
        if not isinstance(node,dict): return
        if str(node.get("key") or "")==str(part_key):
            found.append({"stem":_clean(node.get("stem"),1800),
                          "answer":_clean(node.get("answer"),900),
                          "solution":_clean(node.get("solution"),1200)})
        for child in _children(node): walk(child)
    walk(root)
    return found[0] if found else {"stem":"","answer":"","solution":""}


def generated_tag_stats(db,catalog_version="en-tag-catalog-v1"):
    counts={row[0]:row[1] for row in db.execute("SELECT dedup_status,COUNT(*) FROM english_generated_tags "
        "WHERE subject='英语' AND catalog_version=? GROUP BY dedup_status",(catalog_version,))}
    batch=_dict_row(db,"SELECT * FROM english_tag_generation_batches WHERE subject='英语' "
        "AND catalog_version=? ORDER BY id DESC LIMIT 1",(catalog_version,))
    return {"tag_counts":counts,"latest_batch":batch,"catalog_version":catalog_version}


def decide_generated_tag(db, *, tag_id, reviewer_id, action, target_tag_id=None, note=""):
    if action not in {"distinct","merge","reject"}:
        raise TagGenerationError("标签去重操作无效")
    reviewer=_dict_row(db,"SELECT role,active FROM users WHERE id=?",(reviewer_id,))
    if not reviewer or not reviewer["active"] or reviewer["role"] not in {"admin","teacher"}:
        raise TagGenerationError("只有启用的教师或管理员可以审核标签词条")
    tag=_dict_row(db,"SELECT * FROM english_generated_tags WHERE id=?",(tag_id,))
    if not tag or tag["subject"]!="英语":
        raise TagGenerationError("生成标签不存在")
    if tag["dedup_status"]!="pending_dedup":
        raise TagGenerationError("该标签词条已处理，请刷新页面")
    target=None
    if action=="merge":
        target=_dict_row(db,"SELECT * FROM english_generated_tags WHERE id=?",(target_tag_id,))
        if (not target or target["id"]==tag_id or target["subject"]!=tag["subject"]
                or target["catalog_version"]!=tag["catalog_version"]
                or target["dimension"]!=tag["dimension"]
                or target["dedup_status"] in {"merged","rejected"}):
            raise TagGenerationError("合并目标无效；只能合并到同维度的保留标签")
    timestamp=_now()
    db.execute("SAVEPOINT decide_english_generated_tag")
    try:
        if action=="merge":
            db.execute("UPDATE english_generated_tags SET merged_into_tag_id=?,"
                "updated_at=CURRENT_TIMESTAMP WHERE merged_into_tag_id=? AND dedup_status='merged'",
                (target["id"],tag_id))
        db.execute("""UPDATE english_generated_tags SET dedup_status=?,merged_into_tag_id=?,
            reviewer_id=?,reviewed_at=?,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
            ("merged" if action=="merge" else action,target["id"] if target else None,
             reviewer_id,timestamp,tag_id))
        db.execute("""INSERT INTO english_generated_tag_reviews
            (tag_id,reviewer_id,decision,target_tag_id,note) VALUES(?,?,?,?,?)""",
            (tag_id,reviewer_id,action,target["id"] if target else None,_clean(note,1000)))
        db.execute("RELEASE decide_english_generated_tag")
    except BaseException:
        db.execute("ROLLBACK TO decide_english_generated_tag")
        db.execute("RELEASE decide_english_generated_tag")
        raise
    return {"tag_id":tag_id,"action":action,"target_tag_id":target["id"] if target else None}
