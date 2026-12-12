"""学生题库收录与反馈；不写作答判定、成绩或薄弱点。调用方负责提交事务。"""
import json
import math

from utilities import system_bank as bank

SIMILARITY_SETTING = "student_bank_similarity_policy"
DEFAULT_SIMILARITY_POLICY = {
    "version": "rules-v1", "limit": 5, "tag_weight": 3.0,
    "method_weight": 2.0, "difficulty_weight": 1.0,
    "difficulty_gap": 1.0, "same_exam_weight": 0.3,
    "fallback_without_tags": True,
}
FEEDBACK_LABELS = {"pending": "待核实", "checking": "核实中", "resolved": "已处理"}


class Conflict(ValueError):
    pass


def selected_keys(review, question):
    if not review:
        return []
    keys = json.loads(review["selected_parts"] or "[]")
    # 兼容早期内部 collect_for_review 创建的整题收录。
    return keys or [question["source_key"]]


def review_for(db, student_id, question):
    row = db.execute("SELECT * FROM student_bank_question_reviews WHERE student_id=? AND question_id=?",
                     (student_id, question["id"])).fetchone()
    if not row:
        return None
    result = dict(row)
    result["keys"] = selected_keys(row, question)
    result["status"] = row["status"] if row["status"] in ("open", "reviewed", "mastered") else "open"
    return result


def notebook_card_content(question):
    """Build notebook content with selected-leaf tags and separate parent reference text."""
    scope = selected_leaf_payload(question, question.get("review") or {})
    parts_by_key = {part.get("key"): part for part in bank.walk_parts(question["data"])}
    images = []
    for part in scope["target_parts"]:
        images.extend((parts_by_key.get(part["part_key"]) or {}).get("stem_images") or [])
    for part in scope["mother_context"]["parts"]:
        images.extend((parts_by_key.get(part["part_key"]) or {}).get("stem_images") or [])
    stem = "\n".join(filter(None, [scope["mother_context"]["stem"], scope["target_stem"]]))
    return {
        "stem": stem,
        "tags": scope["target_tags"],
        "target_tags": scope["target_tags"],
        "target_method_tags": scope["target_method_tags"],
        "target_parts": scope["target_parts"],
        "target_stem": scope["target_stem"],
        "target_answer": scope["target_answer"],
        "target_solution": scope["target_solution"],
        "mother_context": scope["mother_context"],
        "answer": scope["target_answer"],
        "solution": scope["target_solution"],
        "image_name": next(iter(dict.fromkeys(images)), ""),
    }


def covered_part_keys(question, keys):
    """整题 / 中间小问包含后代；比较有效范围而非仅比较显式勾选 key。"""
    covered = set()

    def walk(part, inherited=False):
        selected = inherited or part["key"] in keys
        if selected:
            covered.add(part["key"])
        for child in part.get("subquestions") or []:
            walk(child, selected)

    walk(question["data"])
    return covered


def selected_leaf_payload(question, review):
    """Return selected leaf parts as targets and ancestors as reference-only context.

    A collected parent means all of its descendants are selected. Ancestor tags
    are deliberately excluded from ``target_tags``; their prose can still help
    resolve shared conditions or pronouns in a child's stem.
    """
    data = question.get("data") or {}
    parts = list(bank.walk_parts(data))
    keys = set((review or {}).get("keys") or [])
    root_key = data.get("key")
    whole = not keys or root_key in keys
    covered = ({part.get("key") for part in parts} if whole
               else covered_part_keys({"data": data}, keys))
    leaves = [part for part in parts if not (part.get("subquestions") or [])]
    targets = [part for part in leaves if part.get("key") in covered]
    target_keys = {part.get("key") for part in targets}

    context_parts, context_seen = [], set()

    def collect_context(part, ancestors=()):
        children = part.get("subquestions") or []
        if children:
            for child in children:
                collect_context(child, (*ancestors, part))
            return
        if part.get("key") not in target_keys:
            return
        for ancestor in ancestors:
            key = ancestor.get("key")
            if key in context_seen or key in target_keys:
                continue
            context_seen.add(key)
            stem = str(ancestor.get("stem") or "").strip()
            answer = str(ancestor.get("answer") or "").strip()
            solution = str(ancestor.get("solution") or "").strip()
            if stem or answer or solution:
                context_parts.append({
                    "part_key": key,
                    "stem": stem,
                    "answer": answer,
                    "solution": solution,
                    "role": "reference_only",
                })

    if targets:
        collect_context(data)

    selected_parts, target_tags, target_method_tags = [], [], []
    for part in targets:
        tags = bank.tag_names(part.get("tags"))
        methods = bank.tag_names(part.get("method_tags"))
        target_tags.extend(tag for tag in tags if tag not in target_tags)
        target_method_tags.extend(tag for tag in methods if tag not in target_method_tags)
        selected_parts.append({
            "part_key": str(part.get("key") or ""),
            "source_no": str(part.get("source_no") or part.get("no") or ""),
            "stem": str(part.get("stem") or "").strip(),
            "tags": tags,
            "method_tags": methods,
            "answer": str(part.get("answer") or "").strip(),
            "solution": str(part.get("solution") or "").strip(),
        })

    mother_context = {
        "role": "reference_only",
        "parts": context_parts,
        "stem": "\n".join(item["stem"] for item in context_parts),
        "tags": [],
        "method_tags": [],
    }
    return {
        "selected_part_keys": [part["part_key"] for part in selected_parts],
        "target_parts": selected_parts,
        "target_tags": target_tags,
        "target_method_tags": target_method_tags,
        "target_stem": "\n".join(part["stem"] for part in selected_parts if part["stem"]),
        "target_answer": "\n".join(part["answer"] for part in selected_parts if part["answer"]),
        "target_solution": "\n".join(part["solution"] for part in selected_parts if part["solution"]),
        "mother_context": mother_context,
    }


def decorate_parts(question, review, *, reviewing=False, focus_key=""):
    keys = set(review["keys"] if review else [])
    whole = question["source_key"] in keys

    def decorate(part, inherited=False):
        selected = whole or inherited or part["key"] in keys
        children = [decorate(child, selected) for child in part.get("subquestions") or []]
        part["collected"] = selected
        part["explicitly_selected"] = part["key"] in keys
        part["focused"] = part["key"] == focus_key
        # 浏览时也以行标题选题，不用先展开每道小问；已选项及必要祖先仍默认展开。
        part["review_open"] = selected or any(children) or part["focused"]
        return selected or any(children) or part["focused"]

    decorate(question["data"])
    question["review"] = review
    question["whole_selected"] = whole
    question["selected_count"] = len(keys)
    return question


def save_selection(db, student_id, question, keys, *, revision, version):
    paper = bank.get_paper(db, question["paper_id"])
    if paper["content_hash"] != version:
        raise Conflict("题目已被更新，请刷新后重新勾选。")
    valid = {part["key"] for part in bank.walk_parts(question["data"])}
    if len(keys) > bank.MAX_PARTS or any(key not in valid for key in keys):
        raise ValueError("勾选的小问不属于这道母题。")
    keys = list(dict.fromkeys(keys))
    if question["source_key"] in keys:
        keys = [question["source_key"]]
    old = review_for(db, student_id, question)
    if revision != (old["revision"] if old else 0):
        raise Conflict("收录已在其他页面更新，请刷新后重试。")
    if not keys:
        db.execute("DELETE FROM student_bank_question_reviews WHERE student_id=? AND question_id=?",
                   (student_id, question["id"]))
        return None
    # 新增小问需要再次复习；重复保存/取消部分小问不重置已复习。
    status = old["status"] if old else "open"
    if old and covered_part_keys(question, keys) - covered_part_keys(question, old["keys"]):
        status = "open"
    db.execute(
        "INSERT INTO student_bank_question_reviews(student_id,question_id,status,selected_parts,revision) "
        "VALUES(?,?,?,?,1) ON CONFLICT(student_id,question_id) DO UPDATE SET "
        "status=excluded.status,selected_parts=excluded.selected_parts,revision=revision+1,updated_at=CURRENT_TIMESTAMP",
        (student_id, question["id"], status, json.dumps(keys, ensure_ascii=False)))
    return review_for(db, student_id, question)


def notebook_counts(db, student_id):
    row = db.execute(
        "SELECT COUNT(*) AS total,COALESCE(SUM(status='open'),0) AS open,"
        "COALESCE(SUM(status='reviewed'),0) AS reviewed,"
        "COALESCE(SUM(status='mastered'),0) AS mastered FROM student_bank_question_reviews r "
        "JOIN system_bank_questions q ON q.id=r.question_id WHERE student_id=?", (student_id,)).fetchone()
    return dict(row)


def notebook(db, student_id, *, status="", subject="", q="", page=1, per_page=10):
    clauses, params = ["r.student_id=?"], [student_id]
    if status:
        clauses.append("r.status=?")
        params.append(status)
    if subject:
        clauses.append("p.subject=?")
        params.append(subject)
    for word in q.split():
        clauses.append("instr(lower(b.search_text || char(10) || p.title),lower(?))>0")
        params.append(word)
    result = bank._paginate(
        db, "FROM student_bank_question_reviews r JOIN system_bank_questions b ON b.id=r.question_id "
        "JOIN system_bank_papers p ON p.id=b.paper_id WHERE " + " AND ".join(clauses), params,
        order="r.created_at DESC,r.id DESC", page=page, per_page=per_page,
        select="b.*,p.title AS paper_title,p.subject,p.year,p.exam_type")
    for index, row in enumerate(result["rows"]):
        question = bank._question_view(row)
        result["rows"][index] = decorate_parts(question, review_for(db, student_id, question), reviewing=True)
    return result


def similarity_policy(db):
    """持久化的规则 placeholder；未来后台配置/语义检索只需替换此边界。"""
    policy = dict(DEFAULT_SIMILARITY_POLICY)
    row = db.execute("SELECT value FROM settings WHERE teacher_id=0 AND key=?", (SIMILARITY_SETTING,)).fetchone()
    try:
        stored = json.loads(row[0]) if row else {}
    except (TypeError, ValueError):
        stored = {}
    if not isinstance(stored, dict):
        return policy
    for key, default in policy.items():
        value = stored.get(key)
        if isinstance(default, bool):
            if type(value) is bool:
                policy[key] = value
        elif isinstance(default, (int, float)):
            if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 20:
                policy[key] = value
        elif isinstance(value, str) and 0 < len(value) <= 40:
            policy[key] = value
    policy["limit"] = max(1, min(10, int(policy["limit"])))
    return policy


_ENGLISH_GENERIC_TAGS = {
    "英语", "语法", "词汇", "语法和词汇", "语法与词汇", "语法综合", "单项选择", "选择题",
    "选择最佳答案", "grammar", "vocabulary", "grammar & vocabulary", "grammar and vocabulary",
}


def _english_part_tags(part, field="tags"):
    return {tag for tag in bank.tag_names(part.get(field)) if tag.strip().lower() not in _ENGLISH_GENERIC_TAGS}


def _english_similar_parts(db, question, keys, paper, policy):
    """英语按小问考法组合推荐，母题抬头及兄弟小问的标签都不参与匹配。"""
    covered = covered_part_keys(question, keys) if keys else {p["key"] for p in bank.walk_parts(question["data"])}
    references = [p for p in bank.walk_parts(question["data"]) if not p.get("subquestions") and p["key"] in covered]
    rows = db.execute(
        "SELECT b.*,p.title AS paper_title,p.subject,p.year,p.exam_type FROM system_bank_questions b "
        "JOIN system_bank_papers p ON p.id=b.paper_id WHERE p.subject='英语'").fetchall()
    ranked = []
    for row in rows:
        mother = bank._question_view(row)
        for part in bank.walk_parts(mother["data"]):
            if part.get("subquestions"):
                continue
            if question.get("source") != "school" and mother["id"] == question["id"] and part["key"] in covered:
                continue
            tags, methods = _english_part_tags(part), _english_part_tags(part, "method_tags")
            best = None
            for reference in references:
                own_tags = _english_part_tags(reference)
                own_methods = _english_part_tags(reference, "method_tags")
                common_tags, common_methods = own_tags & tags, own_methods & methods
                if not common_tags and not common_methods:
                    continue
                coverage = len(common_tags) / len(own_tags) if own_tags else 0
                complete = bool(own_tags) and own_tags <= tags
                score = policy["tag_weight"] * len(common_tags) + policy["method_weight"] * len(common_methods)
                reasons = []
                if common_tags:
                    prefix = "考点组合匹配：" if complete and len(own_tags) > 1 else "共同考点："
                    reasons.append(prefix + "、".join(sorted(common_tags)))
                    if not complete:
                        reasons.append(f"部分考点匹配：{len(common_tags)}/{len(own_tags)}，不是完整同考法")
                if common_methods:
                    reasons.append("相同方法：" + "、".join(sorted(common_methods)[:2]))
                if reference.get("difficulty") is not None and part.get("difficulty") is not None:
                    gap = abs(float(reference["difficulty"]) - float(part["difficulty"]))
                    if gap <= policy["difficulty_gap"]:
                        score += policy["difficulty_weight"] / (1 + gap)
                        reasons.append("难度接近")
                if mother["exam_type"] == paper["exam_type"]:
                    score += policy["same_exam_weight"]
                rank = (complete, coverage, len(common_tags), len(common_methods), score)
                if best is None or rank > best[0]:
                    best = (rank, reasons, reference)
            if best is None:
                continue
            rank, reasons, reference = best
            item = dict(mother)
            item.update(part_key=part["key"], part_no=part.get("source_no") or part.get("no"),
                        stem=part.get("stem") or "查看小问题干", tags=sorted(tags), difficulty=part.get("difficulty"),
                        matched_reference_no=reference.get("source_no") or reference.get("no"),
                        reasons=reasons, similarity_score=rank[-1])
            ranked.append((rank, item))
    ranked.sort(key=lambda entry: (*[-float(v) for v in entry[0]], entry[1]["id"], entry[1]["part_key"]))
    return [item for _, item in ranked[:policy["limit"]]], {**policy, "version": policy["version"] + "-english-parts", "granularity": "part"}


def similar_questions(db, question, *, keys=(), paper=None):
    policy = similarity_policy(db)
    own_parts = list(bank.walk_parts(question["data"]))
    # 精选小问优先；母题公共标签仍是上下文，不混入未勾选兄弟小问标签。
    if keys and question["source_key"] not in keys:
        relevant = []

        def gather(part, inherited=False):
            selected = inherited or part["key"] in keys
            descendants = any(child["key"] in keys for child in bank.walk_parts(part))
            if selected or descendants:
                relevant.append(part)
                for child in part.get("subquestions") or []:
                    gather(child, selected)

        gather(question["data"])
        own_parts = relevant
    own_tags = {tag for part in own_parts for tag in bank.tag_names(part.get("tags"))}
    own_methods = {tag for part in own_parts for tag in bank.tag_names(part.get("method_tags"))}
    difficulties = [float(part["difficulty"]) for part in own_parts if part.get("difficulty")]
    difficulty = max(difficulties) if difficulties else question.get("difficulty")
    paper = paper if paper is not None else bank.get_paper(db, question["paper_id"])
    subject = paper["subject"]
    # 校内课程可能使用“初中物理”等名称，题库分类使用“物理”；仅归一化已知学科前缀。
    aliases = {prefix + name: name for prefix in ("初中", "高中")
               for name in ("物理", "化学", "数学", "英语", "语文", "生物", "历史", "地理",
                            "政治", "跨学科")}
    subject = aliases.get(subject, subject)
    if subject == "英语":
        return _english_similar_parts(db, question, keys, paper, policy)
    candidates = db.execute(
        "SELECT b.*,p.title AS paper_title,p.subject,p.year,p.exam_type FROM system_bank_questions b "
        "JOIN system_bank_papers p ON p.id=b.paper_id WHERE p.subject=? AND b.id<>?",
        (subject, 0 if question.get("source") == "school" else question["id"])).fetchall()
    ranked = []
    for row in candidates:
        item = bank._question_view(row)
        methods = {tag for part in bank.walk_parts(item["data"]) for tag in bank.tag_names(part.get("method_tags"))}
        shared_tags, shared_methods = own_tags & set(item["tags"]), own_methods & methods
        if own_tags or own_methods:
            if not shared_tags and not shared_methods:
                continue
        elif not policy["fallback_without_tags"]:
            continue
        score = policy["tag_weight"] * len(shared_tags) + policy["method_weight"] * len(shared_methods)
        reasons = []
        if shared_tags:
            reasons.append("共同知识点：" + "、".join(sorted(shared_tags)[:3]))
        if shared_methods:
            reasons.append("相同方法：" + "、".join(sorted(shared_methods)[:2]))
        if not own_tags and not own_methods:
            reasons.append("同科目拓展（标签不足，非精准匹配）")
        if difficulty is not None and item["difficulty"] is not None:
            gap = abs(float(difficulty) - float(item["difficulty"]))
            if gap <= policy["difficulty_gap"]:
                score += policy["difficulty_weight"] / (1 + gap)
                reasons.append("难度接近")
        if item["exam_type"] == paper["exam_type"]:
            score += policy["same_exam_weight"]
        item["reasons"] = reasons
        item["similarity_score"] = score
        ranked.append(item)
    ranked.sort(key=lambda item: (-item["similarity_score"], item["id"]))
    return ranked[:policy["limit"]], policy


def submit_feedback(db, student_id, question, *, part_key, kind, content, version):
    if kind not in ("question", "answer"):
        raise ValueError("请选择试题问题或答案问题。")
    content = content.strip()
    if not 5 <= len(content) <= 2000 or "\x00" in content:
        raise ValueError("请填写 5～2000 字的问题描述。")
    part = next((part for part in bank.walk_parts(question["data"]) if part["key"] == part_key), None)
    if part is None:
        raise ValueError("反馈的小问不属于这道母题。")
    paper = bank.get_paper(db, question["paper_id"])
    if version != paper["content_hash"]:
        raise Conflict("题目内容已更新，请刷新并核对后再提交反馈。")
    # 同一学生的重复提交去重，不合并或公开其他人的留言。
    duplicate = db.execute(
        "SELECT id FROM system_bank_feedback WHERE student_id=? AND question_id=? AND part_key=? "
        "AND kind=? AND content=? AND status<>'resolved'", (student_id, question["id"], part_key, kind, content)).fetchone()
    if duplicate:
        return duplicate[0]
    snapshot = {"paper_title": paper["title"], "subject": paper["subject"], "year": paper["year"],
                "exam_type": paper["exam_type"], "index_code": question["index_code"],
                "question_no": question["question_no"], "part_no": part["source_no"],
                "stem": part.get("stem", "")[:4000], "answer": part.get("answer", "")[:4000],
                "version": version}
    return db.execute(
        "INSERT INTO system_bank_feedback(student_id,question_id,part_key,kind,content,source_snapshot) VALUES(?,?,?,?,?,?)",
        (student_id, question["id"], part_key, kind, content, json.dumps(snapshot, ensure_ascii=False))).lastrowid


def feedback_list(db, *, student_id=None, status="", page=1, teacher_id=None):
    clauses, params = [], []
    if student_id is not None:
        clauses.append("f.student_id=?")
        params.append(student_id)
    if status:
        clauses.append("f.status=?")
        params.append(status)
    if teacher_id is not None:
        clauses.append("(COALESCE(json_extract(f.source_snapshot,'$.source'),'bank')<>'school' OR EXISTS "
                       "(SELECT 1 FROM courses c WHERE c.id=json_extract(f.source_snapshot,'$.course_id') AND "
                       "(c.teacher_id=? OR EXISTS(SELECT 1 FROM course_teachers ct WHERE ct.course_id=c.id AND ct.teacher_id=?))))")
        params.extend([teacher_id, teacher_id])
    result = bank._paginate(
        db, "FROM system_bank_feedback f LEFT JOIN users u ON u.id=f.student_id "
        "LEFT JOIN users h ON h.id=f.handled_by" + (" WHERE " + " AND ".join(clauses) if clauses else ""), params,
        order="f.id DESC", page=page, per_page=20,
        select="f.*,u.display_name AS student_name,h.display_name AS handler_name")
    for item in result["rows"]:
        item["source"] = json.loads(item["source_snapshot"])
    return result
