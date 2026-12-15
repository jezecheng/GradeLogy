"""薄弱点针对性练习：练习包组装、去重、快照、完成入库。

所有 AI 输出都沿用 variant_service + llm.chat 的既有边界；
所有题库/校内真题访问都走 system_bank 模块的公开接口。
"""
import json
import random
import re

from utilities import system_bank as bank
from utilities import student_school_exams as school_exams
from utilities import variant_service


# ----- 来源常量 -----
SOURCE_BANK = "bank"
SOURCE_SCHOOL = "school"
SOURCE_VARIANT = "variant"

MAX_ITEMS_PER_SESSION = 15           # 硬上限
BANK_PER_WEAK = 5                    # 系统题库每薄弱点最多抽
SCHOOL_PER_WEAK = 3                  # 校内真题每薄弱点最多抽
VARIANT_PER_WEAK = 3                 # AI 变式题每薄弱点最多生成

DEDUPE_THRESHOLD = 0.85              # 编辑距离相似度 ≥ 此值视为重复


# ----- Levenshtein 距离 -----

def _edit_distance(a, b):
    """截断到前 800 字符计算，避免超长字符串性能问题。"""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a
    a, b = a[:800], b[:800]
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            curr[j] = min(
                curr[j - 1] + 1,
                prev[j] + 1,
                prev[j - 1] + (0 if ca == cb else 1))
        prev = curr
    return prev[-1]


def _dedupe(items):
    """编辑距离相似度 >= 阈值视为重复，保留先出现的。"""
    kept = []
    for item in items:
        stem_norm = re.sub(r"\s+", "", item["snapshot"]["stem"])
        if not stem_norm:
            continue
        is_dup = False
        for existing in kept:
            e_norm = re.sub(r"\s+", "", existing["snapshot"]["stem"])
            if not e_norm:
                continue
            max_len = max(len(stem_norm), len(e_norm))
            if max_len == 0:
                continue
            dist = _edit_distance(stem_norm, e_norm)
            sim = 1 - dist / max_len
            if sim >= DEDUPE_THRESHOLD:
                is_dup = True
                break
        if not is_dup:
            kept.append(item)
    return kept


# ----- 快照生成 -----

def _snapshot_bank_question(question):
    """把题库母题压缩成轻量快照。"""
    root = question["data"]
    parts = list(bank.walk_parts(root))
    stems, answers, solutions, tags = [], [], [], []
    part_keys = []
    for part in parts:
        part_keys.append(part["key"])
        if part.get("stem"):
            stems.append(str(part["stem"])[:6000])
        if part.get("answer"):
            answers.append(str(part["answer"])[:4000])
        if part.get("solution"):
            solutions.append(str(part["solution"])[:8000])
        tags.extend(bank.tag_names(part.get("tags")))
    return {
        "stem": "\n\n".join(stems)[:10000],
        "answer": "\n\n".join(answers)[:6000],
        "solution": "\n\n".join(solutions)[:10000],
        "tags": list(dict.fromkeys(tags))[:30],
        "source_label": "系统题库",
        "source_meta": f"{question.get('paper_title','')} · {question.get('year','')} · {question.get('exam_type','')}",
        "source_paper": question.get("paper_title", ""),
        "paper_year": question.get("year"),
        "part_keys": part_keys,
    }


def _snapshot_variant(variant, idx, tag_list):
    """AI 变式题的快照。"""
    tested_concepts = list(variant.get("tested_concepts") or tag_list)[:30]
    type_label = variant.get("question_type_label") or "题型待标注"
    return {
        "stem": (variant.get("stem") or "")[:6000],
        "answer": (variant.get("answer") or "")[:4000],
        "solution": (variant.get("solution") or "")[:8000],
        "tags": tested_concepts,
        "question_type": variant.get("question_type") or "",
        "question_type_label": type_label,
        "tested_concepts": tested_concepts,
        "source_label": "AI 变式题",
        "source_meta": f"{type_label} · 情境迁移变式 {idx}",
        "variant_title": variant.get("title") or f"变式 {idx}",
    }


def _snapshot_school_question(row):
    """校内真题的快照。从 exam 发布的 question 数据中提取。"""
    part = row["part"]
    stems = []
    for node in (*row["ancestors"], part):
        text = str(node.get("stem") or node.get("combined_stem") or "").strip()
        if text and text not in stems:
            stems.append(text)
    publication = row["publication"]
    source_no = str(part.get("source_no") or part.get("no") or "")
    return {
        "stem": "\n\n".join(stems)[:10000],
        "answer": str(part.get("answer") or "")[:6000],
        "solution": str(part.get("solution") or "")[:10000],
        "tags": list(dict.fromkeys(row["tags"]))[:30],
        "source_label": "校内考试",
        "source_meta": f"{publication.get('title', '')} · {source_no}",
        "source_paper": publication.get("title", ""),
        "exam_id": publication["exam_id"],
        "publication_id": publication["id"],
        "source_key": row["root"]["key"],
        "practice_source": {
            "publication_id": publication["id"],
            "publication_version": publication["version"],
            "exam_id": publication["exam_id"],
            "source_key": row["root"]["key"],
            "selected_parts": [part["key"]],
        },
    }


# ----- 题库抽题 -----

def _fetch_bank_items(db, tag_list, limit):
    """从系统题库按标签抽母题。"""
    if not tag_list:
        return []
    try:
        result = bank.search_questions(db, tags=tag_list, page=1, per_page=limit * 3)
    except ValueError:
        return []
    items = []
    for q in result.get("rows", [])[:limit]:
        items.append({
            "source": SOURCE_BANK,
            "source_id": q["id"],
            "snapshot": _snapshot_bank_question(q),
        })
    return items


# ----- AI 变式题 -----

def _fetch_variant_items(*, seed_stem, tag_list, subject, api_url, api_key, model,
                        usage_hook=None, selected_parts=None, mother_context=None):
    """生成 AI 变式题；所有 AI 异常静默降级。"""
    if not seed_stem:
        return [], "no_seed"
    try:
        variants, error = variant_service.generate_variant_questions(
            stem=seed_stem, tags=tag_list, subject=subject,
            api_url=api_url, api_key=api_key, model=model,
            usage_hook=usage_hook, selected_parts=selected_parts,
            mother_context=mother_context,
        )
    except Exception:
        return [], "error"
    if error or not variants:
        return [], error or "empty"
    items = []
    for idx, v in enumerate(variants, 1):
        items.append({
            "source": SOURCE_VARIANT,
            "source_id": None,
            "snapshot": _snapshot_variant(v, idx, tag_list),
        })
    return items, ""


# ----- 校内真题抽题 -----

def _fetch_school_items(db, student_id, course_id, tag_list, limit):
    """从学生有权访问且包含参考答案的已发布试卷快照中抽题。"""
    wanted = {str(tag).strip() for tag in tag_list if str(tag).strip()}
    if not wanted or limit <= 0:
        return []
    rows = db.execute(
        "SELECT p.id FROM exam_publications p "
        "JOIN exams e ON e.id=p.exam_id "
        "JOIN enrollments n ON n.course_id=e.course_id "
        "WHERE n.student_id=? AND e.course_id=? AND p.visibility='students' "
        "AND p.include_answers=1 ORDER BY p.created_at DESC,p.id DESC",
        (student_id, course_id)).fetchall()
    items = []

    def collect(part, root, ancestors, inherited_tags, publication):
        part_tags = list(dict.fromkeys(inherited_tags + bank.tag_names(part.get("tags"))))
        children = part.get("subquestions") or []
        if children:
            for child in children:
                collect(child, root, ancestors + [part], part_tags, publication)
            return
        if not wanted.intersection(part_tags) or not str(part.get("answer") or "").strip():
            return
        row = {"part": part, "root": root, "ancestors": ancestors,
               "tags": part_tags, "publication": publication}
        snapshot = _snapshot_school_question(row)
        if snapshot["stem"].strip():
            items.append({"source": SOURCE_SCHOOL, "source_id": publication["id"],
                          "snapshot": snapshot})

    for row in rows:
        publication = school_exams.get_publication(db, student_id, row["id"])
        if not publication or not publication.get("include_answers"):
            continue
        for root in publication.get("questions") or []:
            collect(root, root, [], [], publication)
            if len(items) >= limit:
                return items[:limit]
    return items[:limit]


# ----- 找 AI 变式种子 -----

def find_seed_context(db, student_id, course_id, group_key, tag_list):
    """Return a selected leaf as the target and its ancestors as reference-only text."""
    if str(group_key or "").startswith("n:"):
        try:
            _prefix, graph_id, node_id = str(group_key).split(":", 2)
            manual = db.execute(
                "SELECT q.id,q.source_no,q.stem FROM student_manual_wrong_questions q "
                "JOIN student_manual_question_nodes n ON n.question_id=q.id "
                "WHERE q.student_id=? AND q.course_id=? AND q.dismissed=0 "
                "AND n.graph_id=? AND n.node_id=? AND TRIM(q.stem)<>'' "
                "ORDER BY q.updated_at DESC,q.id DESC LIMIT 1",
                (student_id, course_id, int(graph_id), int(node_id))).fetchone()
            if manual:
                tags = list(dict.fromkeys(str(tag).strip() for tag in tag_list if str(tag).strip()))
                stem = str(manual["stem"])[:8000]
                return {
                    "target_stem": stem,
                    "target_tags": tags,
                    "selected_parts": [{"part_key": str(manual["source_no"] or manual["id"]),
                                        "stem": stem, "tags": tags}],
                    "mother_context": {"role": "reference_only", "parts": [], "stem": "", "tags": []},
                }
        except (TypeError, ValueError):
            return None

    wanted = {str(tag).strip() for tag in tag_list if str(tag).strip()}
    if not wanted:
        return None
    placeholders = ",".join("?" for _ in wanted)
    submissions = db.execute(
        "SELECT DISTINCT s.id,l.id AS lecture_id,l.scope_candidates "
        "FROM submissions s JOIN lectures l ON l.id=s.lecture_id "
        "JOIN questions q ON q.submission_id=s.id "
        "WHERE s.student_id=? AND l.course_id=? AND s.report_published=1 "
        "AND q.verdict IN ('错','半对') AND EXISTS ("
        "SELECT 1 FROM question_tags qt WHERE qt.lecture_id=l.id "
        f"AND qt.tag IN ({placeholders}) AND qt.question_no=q.no) "
        "ORDER BY s.updated_at DESC,s.id DESC",
        (student_id, course_id, *sorted(wanted))).fetchall()

    for submission in submissions:
        try:
            candidates = json.loads(submission["scope_candidates"] or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(candidates, list):
            continue
        tagged = db.execute(
            "SELECT DISTINCT qt.question_key,qt.question_no,qt.tag FROM question_tags qt "
            "JOIN questions q ON q.submission_id=? AND q.no=qt.question_no "
            "WHERE qt.lecture_id=? AND q.verdict IN ('错','半对') AND qt.tag IN (" +
            placeholders + ")",
            (submission["id"], submission["lecture_id"], *sorted(wanted))).fetchall()
        tags_by_key, tags_by_number = {}, {}
        for row in tagged:
            tag = str(row["tag"] or "").strip()
            if not tag:
                continue
            if row["question_key"]:
                tags_by_key.setdefault(str(row["question_key"]), set()).add(tag)
            if row["question_no"]:
                tags_by_number.setdefault(str(row["question_no"]), set()).add(tag)
        keys, numbers = set(tags_by_key), set(tags_by_number)

        def walk(nodes, parents=()):
            for node in nodes or []:
                if not isinstance(node, dict):
                    continue
                children = node.get("subquestions") or []
                if children:
                    yield from walk(children, parents + (node,))
                    continue
                key = str(node.get("key") or "")
                number = str(node.get("source_no") or node.get("no") or "")
                if key not in keys and number not in numbers:
                    continue
                leaf_stem = str(node.get("stem") or node.get("combined_stem") or "").strip()
                parent_parts, parent_seen = [], set()
                for part in parents:
                    parent_stem = str(part.get("stem") or part.get("combined_stem") or "").strip()
                    parent_key = str(part.get("key") or "")
                    if parent_stem and parent_stem not in parent_seen:
                        parent_seen.add(parent_stem)
                        parent_parts.append({"part_key": parent_key, "stem": parent_stem,
                                             "role": "reference_only"})
                matched_tags = sorted(tags_by_key.get(key, set()) | tags_by_number.get(number, set()))
                if leaf_stem:
                    yield {
                        "target_stem": leaf_stem,
                        "target_tags": matched_tags,
                        "selected_parts": [{"part_key": key, "source_no": number,
                                            "stem": leaf_stem, "tags": matched_tags}],
                        "mother_context": {
                            "role": "reference_only", "parts": parent_parts,
                            "stem": "\n".join(part["stem"] for part in parent_parts),
                            "tags": [],
                        },
                    }

        seed = next(walk(candidates), None)
        if seed:
            return seed
    return None


def find_seed_stem(db, student_id, course_id, group_key, tag_list):
    """Compatibility wrapper; returns the target leaf, never parent labels/text."""
    context = find_seed_context(db, student_id, course_id, group_key, tag_list)
    return context["target_stem"] if context else None


# ----- 限流检查 -----

def _check_request_rate(db, student_id, group_key):
    """检查 prepare 是否触发限流。

    规则：同 student 每小时 10 次；同 weak_point_group 每 30 分钟 1 次。
    返回 (ok: bool, error: str)。
    """
    per_hour = db.execute("""
        SELECT COUNT(*) FROM student_practice_requests
        WHERE student_id=? AND created_at >= datetime('now','-1 hour')
    """, (student_id,)).fetchone()[0]
    if per_hour >= 10:
        return False, "练习准备次数已达上限（每小时 10 次），请稍后再试"

    per_group_30m = db.execute("""
        SELECT COUNT(*) FROM student_practice_requests
        WHERE student_id=? AND weak_point_group=?
          AND created_at >= datetime('now','-30 minutes')
    """, (student_id, group_key)).fetchone()[0]
    if per_group_30m >= 1:
        return False, "这个薄弱点刚刚练过，请换一个知识点试试，或等待 30 分钟后再练"

    return True, ""


def reserve_request(db, student_id, group_key):
    """Atomically reserve a rate-limit slot before any model request starts."""
    db.execute("BEGIN IMMEDIATE")
    try:
        ok, error = _check_request_rate(db, student_id, group_key)
        if not ok:
            raise PermissionError(error)
        cursor = db.execute(
            "INSERT INTO student_practice_requests(student_id,weak_point_group) VALUES(?,?)",
            (student_id, group_key))
        db.commit()
        return cursor.lastrowid
    except Exception:
        db.rollback()
        raise


def release_request(db, student_id, request_id):
    """Release a reservation if no practice session was persisted."""
    if not request_id:
        return
    db.execute("DELETE FROM student_practice_requests WHERE id=? AND student_id=?",
               (request_id, student_id))
    db.commit()


# ----- 公开入口：准备练习包 -----

def prepare_session(db, student_id, course_id, group_key, group_title,
                    tag_list, subject, *, api_endpoint=None, usage_hook=None,
                    seed_stem=None, request_id=None, chat_mode=False):
    """组装一个薄弱点的针对性练习包。

    api_endpoint: (api_url, api_key, model) 三元组，None 表示不生成 AI 变式。
    返回: {"session_id": int, "item_count": int, "sources": dict}
    异常: HTTPException 等价——由调用方转为 Flask 错误响应。
    """
    owns_reservation = request_id is None
    if owns_reservation:
        request_id = reserve_request(db, student_id, group_key)
    else:
        reserved = db.execute(
            "SELECT 1 FROM student_practice_requests WHERE id=? AND student_id=? "
            "AND weak_point_group=?", (request_id, student_id, group_key)).fetchone()
        if not reserved:
            raise PermissionError("练习请求已失效，请重新发起")

    try:
        bank_items = _fetch_bank_items(db, tag_list, BANK_PER_WEAK)
        school_items = _fetch_school_items(db, student_id, course_id, tag_list, SCHOOL_PER_WEAK)

        variant_items, variant_error = [], ""
        if api_endpoint:
            seed_context = ({"target_stem": seed_stem, "target_tags": list(tag_list),
                             "selected_parts": [{"stem": seed_stem, "tags": list(tag_list)}],
                             "mother_context": {"role": "reference_only", "parts": [],
                                                "stem": "", "tags": []}}
                            if seed_stem else
                            find_seed_context(db, student_id, course_id, group_key, tag_list))
            if seed_context:
                variant_items, variant_error = _fetch_variant_items(
                    seed_stem=seed_context["target_stem"],
                    tag_list=seed_context.get("target_tags") or [], subject=subject,
                    api_url=api_endpoint[0], api_key=api_endpoint[1], model=api_endpoint[2],
                    usage_hook=usage_hook,
                    selected_parts=seed_context.get("selected_parts"),
                    mother_context=seed_context.get("mother_context"),
                )
            else:
                variant_error = "未找到本人已发布错题题干，未生成 AI 变式题"

        all_items = _dedupe(bank_items + school_items + variant_items)
        random.shuffle(all_items)
        all_items = all_items[:MAX_ITEMS_PER_SESSION]
        if not all_items:
            raise RuntimeError("题库和校内真题都没找到匹配的知识点考题")

        db.execute("BEGIN IMMEDIATE")
        cur = db.execute("""
            INSERT INTO student_practice_sessions
            (student_id, course_id, weak_point_group, weak_point_title, total_count)
            VALUES (?,?,?,?,?)
        """, (student_id, course_id, group_key, group_title, len(all_items)))
        session_id = cur.lastrowid

        for i, item in enumerate(all_items, 1):
            snapshot = dict(item["snapshot"])
            if chat_mode:
                # Preserve the no-automatic-notebook-write boundary even if this
                # owner later opens the legacy session URL directly.
                snapshot["assistant_chat_practice"] = True
            db.execute("""
                INSERT INTO student_practice_items
                (session_id, item_index, source, source_id, source_json)
                VALUES (?,?,?,?,?)
            """, (session_id, i, item["source"], item.get("source_id"),
                  json.dumps(snapshot, ensure_ascii=False)))

        db.commit()
    except Exception:
        db.rollback()
        if owns_reservation:
            release_request(db, student_id, request_id)
        raise

    return {
        "session_id": session_id,
        "item_count": len(all_items),
        "sources": {
            SOURCE_BANK: sum(1 for i in all_items if i["source"] == SOURCE_BANK),
            SOURCE_SCHOOL: sum(1 for i in all_items if i["source"] == SOURCE_SCHOOL),
            SOURCE_VARIANT: sum(1 for i in all_items if i["source"] == SOURCE_VARIANT),
        },
        "has_ai": bool(variant_items),
        "variant_error": variant_error,
        "subject": subject,
    }


# ----- 公开入口：保存单题 -----

def save_item(db, session_id, item_index, my_answer, my_judge, *, student_id):
    """保存一道题的学生作答和自我判定。返回进度字典。"""
    session = db.execute(
        "SELECT * FROM student_practice_sessions WHERE id=?", (session_id,)
    ).fetchone()
    if not session or session["student_id"] != student_id:
        raise PermissionError("无权修改此练习")
    if session["status"] not in ("active", "paused"):
        raise ValueError("会话已结束，无法修改")

    row = db.execute(
        "SELECT * FROM student_practice_items WHERE session_id=? AND item_index=?",
        (session_id, item_index)
    ).fetchone()
    if not row:
        raise ValueError("题目不存在")

    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("""
            UPDATE student_practice_items
            SET my_answer=?, my_judge=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
        """, (my_answer, my_judge, row["id"]))

        counts = db.execute("""
            SELECT
              COUNT(*) as cnt,
              SUM(CASE WHEN my_judge='right' THEN 1 ELSE 0 END) as right_c,
              SUM(CASE WHEN my_judge='partial' THEN 1 ELSE 0 END) as partial_c,
              SUM(CASE WHEN my_judge='wrong' THEN 1 ELSE 0 END) as wrong_c,
              SUM(CASE WHEN my_judge='skip' THEN 1 ELSE 0 END) as skip_c
            FROM student_practice_items
            WHERE session_id=? AND my_judge IS NOT NULL
        """, (session_id,)).fetchone()

        db.execute("""
            UPDATE student_practice_sessions
            SET right_count=?, partial_count=?, wrong_count=?,
                skipped_count=?, answered_count=?, status='active'
            WHERE id=?
        """, (counts["right_c"], counts["partial_c"],
              counts["wrong_c"], counts["skip_c"], counts["cnt"], session_id))

        next_row = db.execute("""
            SELECT item_index FROM student_practice_items
            WHERE session_id=? AND my_judge IS NULL
            ORDER BY item_index LIMIT 1
        """, (session_id,)).fetchone()

        db.commit()
    except Exception:
        db.rollback()
        raise

    answered = counts["cnt"] or 0
    self_rate = round(counts["right_c"] / answered * 100) if answered else 0
    return {
        "saved_index": item_index,
        "next_index": next_row["item_index"] if next_row else None,
        "progress": {
            "total": session["total_count"],
            "answered": answered,
            "right": counts["right_c"],
            "partial": counts["partial_c"],
            "wrong": counts["wrong_c"],
            "skipped": counts["skip_c"],
            "self_rate": self_rate,
        },
        "all_answered": next_row is None,
    }


def get_chat_item(db, session_id, *, student_id, item_index=None, reveal=False):
    """Return one practice prompt; hidden answer/solution are excluded until judged.

    This projection is deliberately separate from ``get_session``, whose legacy
    template payload contains the entire practice pack including answer snapshots.
    """
    session = db.execute(
        "SELECT id,student_id,status,total_count,answered_count,weak_point_title "
        "FROM student_practice_sessions WHERE id=?", (session_id,)).fetchone()
    if not session or session["student_id"] != student_id:
        return None
    if session["status"] != "active" and not (reveal and item_index is not None):
        return {"session_id": session_id, "done": True,
                "total_count": session["total_count"],
                "answered_count": session["answered_count"]}
    if item_index is None:
        row = db.execute(
            "SELECT * FROM student_practice_items WHERE session_id=? AND my_judge IS NULL "
            "ORDER BY item_index LIMIT 1", (session_id,)).fetchone()
    else:
        row = db.execute(
            "SELECT * FROM student_practice_items WHERE session_id=? AND item_index=?",
            (session_id, item_index)).fetchone()
    if not row:
        return {"session_id": session_id, "done": True,
                "total_count": session["total_count"],
                "answered_count": session["answered_count"]}
    try:
        snapshot = json.loads(row["source_json"] or "{}")
    except (TypeError, ValueError):
        snapshot = {}
    if not isinstance(snapshot, dict):
        snapshot = {}
    item = {
        "session_id": session_id,
        "item_index": row["item_index"],
        "total_count": session["total_count"],
        "title": str(session["weak_point_title"] or "针对性练习")[:200],
        "stem": str(snapshot.get("stem") or "")[:10000],
        "source_label": str(snapshot.get("source_label") or "练习题")[:60],
        "source_meta": str(snapshot.get("source_meta") or "")[:240],
        "tags": [str(tag)[:100] for tag in (snapshot.get("tags") or [])[:12]
                 if isinstance(tag, str)] if isinstance(snapshot.get("tags"), list) else [],
        "done": False,
    }
    # Even a forged reveal request cannot retrieve a key before a saved attempt.
    if reveal and row["my_judge"] is not None:
        item.update({
            "my_answer": str(row["my_answer"] or "")[:5000],
            "self_judge": row["my_judge"],
            "reference_answer": str(snapshot.get("answer") or "")[:6000],
            "solution": str(snapshot.get("solution") or "")[:10000],
        })
    return item


def submit_chat_item(db, session_id, item_index, answer, self_judge, *, student_id):
    """Persist one student response, then reveal its reference answer/solution."""
    db.execute("BEGIN IMMEDIATE")
    try:
        session = db.execute(
            "SELECT * FROM student_practice_sessions WHERE id=?", (session_id,)).fetchone()
        if not session or session["student_id"] != student_id:
            raise PermissionError("无权访问此练习")
        row = db.execute(
            "SELECT * FROM student_practice_items WHERE session_id=? AND item_index=?",
            (session_id, item_index)).fetchone()
        if not row:
            raise ValueError("题目不存在或已失效")
        if row["my_judge"] is not None:
            if row["my_answer"] != answer or row["my_judge"] != self_judge:
                raise ValueError("这道题已提交过不同作答")
            db.commit()
            return {"item": get_chat_item(db, session_id, student_id=student_id,
                                          item_index=item_index, reveal=True),
                    "progress": _chat_progress(db, session_id),
                    "all_answered": session["answered_count"] >= session["total_count"],
                    "already_submitted": True}
        if session["status"] != "active":
            raise ValueError("练习已结束，无法继续提交")
        current = db.execute(
            "SELECT item_index FROM student_practice_items WHERE session_id=? AND my_judge IS NULL "
            "ORDER BY item_index LIMIT 1", (session_id,)).fetchone()
        if not current or current["item_index"] != item_index:
            raise ValueError("请先完成当前题，再继续下一题")

        db.execute(
            "UPDATE student_practice_items SET my_answer=?,my_judge=?,updated_at=CURRENT_TIMESTAMP "
            "WHERE session_id=? AND item_index=? AND my_judge IS NULL",
            (answer, self_judge, session_id, item_index))
        counts = db.execute(
            "SELECT COUNT(*) AS answered,SUM(CASE WHEN my_judge='right' THEN 1 ELSE 0 END) AS right_c,"
            "SUM(CASE WHEN my_judge='partial' THEN 1 ELSE 0 END) AS partial_c,"
            "SUM(CASE WHEN my_judge='wrong' THEN 1 ELSE 0 END) AS wrong_c,"
            "SUM(CASE WHEN my_judge='skip' THEN 1 ELSE 0 END) AS skip_c "
            "FROM student_practice_items WHERE session_id=? AND my_judge IS NOT NULL",
            (session_id,)).fetchone()
        next_row = db.execute(
            "SELECT item_index FROM student_practice_items WHERE session_id=? AND my_judge IS NULL "
            "ORDER BY item_index LIMIT 1", (session_id,)).fetchone()
        all_answered = next_row is None
        db.execute(
            "UPDATE student_practice_sessions SET right_count=?,partial_count=?,wrong_count=?,"
            "skipped_count=?,answered_count=?,status=?,"
            "finished_at=CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE finished_at END WHERE id=?",
            (counts["right_c"] or 0, counts["partial_c"] or 0, counts["wrong_c"] or 0,
             counts["skip_c"] or 0, counts["answered"] or 0,
             "done" if all_answered else "active", 1 if all_answered else 0, session_id))
        db.commit()
    except Exception:
        db.rollback()
        raise

    answered = counts["answered"] or 0
    progress = {"total": session["total_count"], "answered": answered,
                "right": counts["right_c"] or 0, "partial": counts["partial_c"] or 0,
                "wrong": counts["wrong_c"] or 0, "skipped": counts["skip_c"] or 0,
                "self_rate": round((counts["right_c"] or 0) / answered * 100) if answered else 0}
    return {"item": get_chat_item(db, session_id, student_id=student_id,
                                  item_index=item_index, reveal=True),
            "progress": progress, "all_answered": all_answered,
            "already_submitted": False}


def _chat_progress(db, session_id):
    row = db.execute(
        "SELECT total_count,answered_count,right_count,partial_count,wrong_count,skipped_count "
        "FROM student_practice_sessions WHERE id=?", (session_id,)).fetchone()
    return {"total": row["total_count"], "answered": row["answered_count"],
            "right": row["right_count"], "partial": row["partial_count"],
            "wrong": row["wrong_count"], "skipped": row["skipped_count"]}


# ----- 公开入口：完成练习（错题自动入库） -----

def finish_session(db, session_id, *, student_id):
    """完成练习，自动把 wrong/partial 的题库/校内真题加入错题本。"""
    session = db.execute(
        "SELECT * FROM student_practice_sessions WHERE id=?", (session_id,)
    ).fetchone()
    if not session or session["student_id"] != student_id:
        raise PermissionError("无权操作此练习")
    if session["status"] in ("done", "abandoned"):
        return  # 幂等

    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("""
            UPDATE student_practice_sessions
            SET status='done', finished_at=CURRENT_TIMESTAMP
            WHERE id=? AND status IN ('active','paused')
        """, (session_id,))

        wrong_items = db.execute("""
            SELECT * FROM student_practice_items
            WHERE session_id=? AND my_judge IN ('wrong','partial')
        """, (session_id,)).fetchall()

        for item in wrong_items:
            try:
                snapshot = json.loads(item["source_json"] or "{}")
            except (TypeError, ValueError):
                snapshot = {}
            if not isinstance(snapshot, dict):
                snapshot = {}
            if isinstance(snapshot, dict) and snapshot.get("assistant_chat_practice") is True:
                # The conversational flow requires separate notebook confirmation;
                # legacy finish must not silently collect its self-ratings.
                continue
            if item["source"] == SOURCE_BANK and item["source_id"]:
                db.execute("""
                    INSERT OR IGNORE INTO student_bank_question_reviews
                    (student_id, question_id, status, selected_parts)
                    VALUES (?, ?, 'open', '[]')
                """, (student_id, item["source_id"]))
            elif item["source"] == SOURCE_SCHOOL:
                source = snapshot.get("practice_source") or {}
                publication_id = int(source.get("publication_id") or item["source_id"] or 0)
                publication = school_exams.get_publication(db, student_id, publication_id)
                if (not publication or source.get("publication_version") != publication["version"]):
                    continue
                question = school_exams.question_view(publication, source.get("source_key", ""))
                if not question:
                    continue
                existing = school_exams.review_for(db, student_id, question)
                selected = list(existing["keys"]) if existing else []
                selected.extend(source.get("selected_parts") or [])
                school_exams.save_selection(
                    db, student_id, publication, question, selected,
                    revision=existing["revision"] if existing else 0,
                    version=publication["version"])

        db.commit()
    except Exception:
        db.rollback()
        raise


# ----- 公开入口：放弃练习 -----

def abandon_session(db, session_id, *, student_id):
    """放弃练习。已判定的题目不自动入库（区分完成 vs 放弃）。"""
    session = db.execute(
        "SELECT * FROM student_practice_sessions WHERE id=?", (session_id,)
    ).fetchone()
    if not session or session["student_id"] != student_id:
        raise PermissionError("无权操作此练习")
    if session["status"] in ("done", "abandoned"):
        return
    db.execute("""
        UPDATE student_practice_sessions
        SET status='abandoned', finished_at=CURRENT_TIMESTAMP
        WHERE id=? AND status IN ('active','paused')
    """, (session_id,))
    db.commit()


# ----- 公开入口：读取会话详情（给模板用） -----

def get_session(db, session_id, *, student_id, preferred_item_index=None):
    """返回完整会话数据，包含导航点信息。

    preferred_item_index: 如果指定，优先返回该 index 作为 current_item。
                          用于底部答题卡点击跳转（?item=N）。
    """
    session = db.execute(
        "SELECT * FROM student_practice_sessions WHERE id=?", (session_id,)
    ).fetchone()
    if not session or session["student_id"] != student_id:
        return None

    raw_items = db.execute("""
        SELECT * FROM student_practice_items
        WHERE session_id=? ORDER BY item_index
    """, (session_id,)).fetchall()
    items = []
    for raw in raw_items:
        item = dict(raw)
        if item.get("my_judge") is None:
            try:
                snapshot = json.loads(item.get("source_json") or "{}")
            except (TypeError, ValueError):
                snapshot = None
            if isinstance(snapshot, dict):
                # The legacy practice page must not ship hidden answers in HTML/JSON
                # before a student submits and self-judges this item.
                snapshot.pop("answer", None)
                snapshot.pop("solution", None)
                item["source_json"] = json.dumps(snapshot, ensure_ascii=False)
        items.append(item)

    # 找当前题：优先 preferred → 第一个 my_judge IS NULL → 最后一道
    current_item = None
    if preferred_item_index is not None:
        for it in items:
            if it["item_index"] == preferred_item_index:
                current_item = it
                break
    if current_item is None:
        for it in items:
            if it["my_judge"] is None:
                current_item = it
                break
    if current_item is None and items:
        current_item = items[-1]

    # 导航点：每题的状态
    navigation = []
    for it in items:
        snapshot = json.loads(it["source_json"])
        navigation.append({
            "index": it["item_index"],
            "judge": it["my_judge"],
            "source": it["source"],
            "stem_preview": (snapshot.get("stem") or "")[:40],
        })

    # 汇总统计
    answered = sum(1 for it in items if it["my_judge"] is not None)
    answered_right = sum(1 for it in items if it["my_judge"] == "right")
    answered_partial = sum(1 for it in items if it["my_judge"] == "partial")
    answered_wrong = sum(1 for it in items if it["my_judge"] == "wrong")
    answered_skip = sum(1 for it in items if it["my_judge"] == "skip")
    self_rate = round(answered_right / answered * 100) if answered else None

    # 来源汇总
    sources_summary = {}
    for it in items:
        sources_summary[it["source"]] = sources_summary.get(it["source"], 0) + 1

    return {
        "session": dict(session),
        "items": [dict(it) for it in items],
        "current_item": dict(current_item) if current_item else None,
        "navigation": navigation,
        "stats": {
            "total": session["total_count"],
            "answered": answered,
            "right": answered_right,
            "partial": answered_partial,
            "wrong": answered_wrong,
            "skipped": answered_skip,
            "self_rate": self_rate,
            "progress_pct": round(answered / max(session["total_count"], 1) * 100),
        },
        "sources_summary": sources_summary,
    }


# ----- 公开入口：汇总页数据 -----

def get_summary(db, session_id, *, student_id):
    """完成练习后的汇总数据。"""
    detail = get_session(db, session_id, student_id=student_id)
    if not detail:
        return None
    session = detail["session"]
    if session["status"] != "done":
        return None

    # 找薄弱点原始作业错误率
    wp_row = db.execute("""
        SELECT total_count, wrong_count, partial_count, right_count
        FROM student_weak_points
        WHERE student_id=? AND course_id=? AND (node_id=? OR tag LIKE ?)
        ORDER BY updated_at DESC LIMIT 1
    """, (student_id, session["course_id"], 0, f"%{session['weak_point_group']}%"))
    wp = wp_row.fetchone()
    prev_rate = None
    if wp and wp["total_count"] > 0:
        wrong = (wp["wrong_count"] or 0) + round((wp["partial_count"] or 0) * 0.5)
        prev_rate = round(wrong / wp["total_count"] * 100)

    # 推荐文案
    self_rate = detail["stats"]["self_rate"] or 0
    if self_rate >= 80:
        recommendation = "can_master"
        summary_text = "这次自测正确率很高，可以考虑标记为「已掌握」了"
    elif self_rate >= 60:
        recommendation = "can_review"
        summary_text = "这个薄弱点可以标记为「已复习」了"
    else:
        recommendation = "keep_going"
        summary_text = "这个知识点你还需要继续巩固，再练一轮试试？"

    # 错题列表（wrong + partial）
    wrong_list = []
    for item in detail["items"]:
        if item["my_judge"] in ("wrong", "partial"):
            snapshot = json.loads(item["source_json"])
            chat_practice = snapshot.get("assistant_chat_practice") is True
            wrong_list.append({
                "index": item["item_index"],
                "source": item["source"],
                "source_label": snapshot.get("source_label", ""),
                "source_meta": snapshot.get("source_meta", ""),
                "stem_preview": (snapshot.get("stem") or "")[:80],
                "my_answer": item["my_answer"] or "",
                "my_judge": item["my_judge"],
                "answer": snapshot.get("answer", ""),
                "can_add_notebook": (not chat_practice
                                     and item["source"] in (SOURCE_BANK, SOURCE_SCHOOL)
                                     and bool(item["source_id"])),
                "chat_practice": chat_practice,
            })

    return {
        "session": detail["session"],
        "stats": detail["stats"],
        "prev_error_rate": prev_rate,
        "self_rate": self_rate,
        "recommendation": recommendation,
        "summary_text": summary_text,
        "wrong_list": wrong_list,
    }


# ----- 公开入口：薄弱点卡片附加查询（模板用） -----

def weak_point_practice_stats(db, student_id, course_id, group_key):
    """查某薄弱点本月练习统计。"""
    row = db.execute("""
        SELECT
          COUNT(ps.id) as practice_count,
          SUM(CASE WHEN psi.my_judge='right' THEN 1 ELSE 0 END) as right_t,
          SUM(CASE WHEN psi.my_judge IN ('wrong','partial') THEN 1 ELSE 0 END) as wrong_t,
          COUNT(psi.id) as total_t
        FROM student_practice_sessions ps
        LEFT JOIN student_practice_items psi ON psi.session_id = ps.id
          AND psi.my_judge IS NOT NULL
        WHERE ps.student_id=? AND ps.course_id=? AND ps.status='done'
          AND ps.weak_point_group=?
          AND ps.started_at >= date('now', 'start of month')
    """, (student_id, course_id, group_key)).fetchone()
    total = row["total_t"] or 0
    rate = round(row["right_t"] / total * 100) if total else None
    return {
        "practice_count": row["practice_count"] or 0,
        "practiced_t": total,
        "practice_right_t": row["right_t"] or 0,
        "practice_wrong_t": row["wrong_t"] or 0,
        "practice_rate": rate,
    }


def recent_practice_history(db, student_id, limit=10):
    """查最近 N 次练习（不管哪个薄弱点）。"""
    rows = db.execute("""
        SELECT ps.id, ps.weak_point_title, ps.total_count, ps.right_count,
               ps.partial_count, ps.wrong_count, ps.skipped_count, ps.status,
               ps.started_at, ps.finished_at, ps.course_id
        FROM student_practice_sessions ps
        WHERE ps.student_id=? AND ps.status IN ('done','abandoned')
        ORDER BY ps.started_at DESC LIMIT ?
    """, (student_id, limit)).fetchall()
    return [dict(r) for r in rows]
