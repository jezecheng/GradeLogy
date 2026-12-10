"""薄弱点针对性练习：练习包组装、去重、快照、完成入库。

所有 AI 输出都沿用 variant_service + llm.chat 的既有边界；
所有题库/校内真题访问都走 system_bank 模块的公开接口。
"""
import json
import os
import random
import re

from utilities import system_bank as bank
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
                curr[j] + 1,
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
    return {
        "stem": (variant.get("stem") or "")[:6000],
        "answer": (variant.get("answer") or "")[:4000],
        "solution": (variant.get("solution") or "")[:8000],
        "tags": list(tag_list)[:30],
        "source_label": "AI 变式题",
        "source_meta": f"情境迁移变式 {idx}",
        "variant_title": variant.get("title") or f"变式 {idx}",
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
                        usage_hook=None):
    """生成 AI 变式题；所有 AI 异常静默降级。"""
    if not seed_stem:
        return [], "no_seed"
    try:
        variants, error = variant_service.generate_variant_questions(
            stem=seed_stem, tags=tag_list, subject=subject,
            api_url=api_url, api_key=api_key, model=model,
            usage_hook=usage_hook,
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
    """从学生可见的校内发布快照中按标签抽母题。

    校内题目存放在 exam_publications.questions_json（按发布快照保存），
    只读取 students/self 可见性且学生已选课的发布，避免把教师草稿做成练习题。
    """
    if not tag_list or limit <= 0:
        return []
    wanted = {str(tag).strip() for tag in tag_list if str(tag).strip()}
    if not wanted:
        return []
    try:
        rows = db.execute("""
            SELECT p.id AS publication_id, p.questions_json,
                   e.id AS exam_id, e.title AS exam_title
            FROM exam_publications p
            JOIN exams e ON e.id = p.exam_id
            JOIN enrollments n ON n.course_id = e.course_id AND n.student_id = ?
            WHERE e.course_id = ?
              AND p.visibility IN ('students', 'self')
            ORDER BY p.id DESC LIMIT 20
        """, (student_id, course_id)).fetchall()
    except Exception:
        # 表结构异常时降级为空列表，不影响题库与 AI 变式组装
        return []

    items = []
    seen = set()
    for row in rows:
        try:
            questions = json.loads(row["questions_json"] or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(questions, list):
            continue
        for question in questions:
            if not isinstance(question, dict):
                continue
            parts = list(bank.walk_parts(question))
            tags = list(dict.fromkeys(
                tag for part in parts for tag in bank.tag_names(part.get("tags"))))
            if not wanted.intersection(tags):
                continue
            source_key = str(question.get("key") or "")
            dedupe_key = (row["exam_id"], source_key)
            if not source_key or dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            stems, answers, solutions = [], [], []
            for part in parts:
                if part.get("stem"):
                    stems.append(str(part["stem"])[:6000])
                if part.get("answer"):
                    answers.append(str(part["answer"])[:4000])
                if part.get("solution"):
                    solutions.append(str(part["solution"])[:8000])
            items.append({
                "source": SOURCE_SCHOOL,
                "source_id": row["publication_id"],
                "snapshot": {
                    "stem": "\n\n".join(stems)[:10000],
                    "answer": "\n\n".join(answers)[:6000],
                    "solution": "\n\n".join(solutions)[:10000],
                    "tags": tags[:30],
                    "source_label": "校内真题",
                    "source_meta": f"{row['exam_title'] or ''} · 校内考试",
                    "source_paper": row["exam_title"] or "",
                    "exam_title": row["exam_title"] or "",
                    "exam_id": row["exam_id"],
                    "publication_id": row["publication_id"],
                    "source_key": source_key,
                },
            })
            if len(items) >= limit:
                return items
    return items


# ----- 找 AI 变式种子 -----

def _find_seed_stem(db, student_id, group_key):
    """找该薄弱点关联的最近一道已发布错题题干作为 AI 变式种子。"""
    # student_weak_points 是 per tag 的，group_key 里有 node 信息
    rows = db.execute("""
        SELECT wp.tag, wp.source_submission_id
        FROM student_weak_points wp
        WHERE wp.student_id=? AND (wp.node_id=? OR wp.tag LIKE ?)
        ORDER BY wp.updated_at DESC LIMIT 1
    """, (student_id, 0, f"%{group_key}%"))
    row = rows.fetchone()
    if not row or not row["source_submission_id"]:
        return None
    # 找最近一次已发布的该 submission 的题干
    sub_rows = db.execute("""
        SELECT DISTINCT gr.question_index, gr.stem
        FROM grading_results gr
        WHERE gr.submission_id=? AND gr.stem IS NOT NULL AND gr.stem != ''
        ORDER BY gr.question_index
    """, (row["source_submission_id"],))
    stems = [r["stem"] for r in sub_rows.fetchall() if r["stem"]]
    return "\n\n".join(stems)[:8000] if stems else None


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


# ----- 公开入口：准备练习包 -----

def prepare_session(db, student_id, course_id, group_key, group_title,
                    tag_list, subject, *, api_endpoint=None, usage_hook=None):
    """组装一个薄弱点的针对性练习包。

    api_endpoint: (api_url, api_key, model) 三元组，None 表示不生成 AI 变式。
    返回: {"session_id": int, "item_count": int, "sources": dict}
    异常: HTTPException 等价——由调用方转为 Flask 错误响应。
    """
    ok, err = _check_request_rate(db, student_id, group_key)
    if not ok:
        raise PermissionError(err)

    bank_items = _fetch_bank_items(db, tag_list, BANK_PER_WEAK)
    school_items = _fetch_school_items(db, student_id, course_id, tag_list, SCHOOL_PER_WEAK)

    variant_items = []
    if api_endpoint:
        seed = _find_seed_stem(db, student_id, group_key)
        variant_items, _err = _fetch_variant_items(
            seed_stem=seed, tag_list=tag_list, subject=subject,
            api_url=api_endpoint[0], api_key=api_endpoint[1], model=api_endpoint[2],
            usage_hook=usage_hook,
        )

    all_items = bank_items + school_items + variant_items
    all_items = _dedupe(all_items)
    random.shuffle(all_items)
    all_items = all_items[:MAX_ITEMS_PER_SESSION]

    if not all_items:
        raise RuntimeError("题库和校内真题都没找到匹配的知识点考题")

    db.execute("BEGIN IMMEDIATE")
    try:
        cur = db.execute("""
            INSERT INTO student_practice_sessions
            (student_id, course_id, weak_point_group, weak_point_title, total_count)
            VALUES (?,?,?,?,?)
        """, (student_id, course_id, group_key, group_title, len(all_items)))
        session_id = cur.lastrowid

        for i, item in enumerate(all_items, 1):
            db.execute("""
                INSERT INTO student_practice_items
                (session_id, item_index, source, source_id, source_json)
                VALUES (?,?,?,?,?)
            """, (session_id, i, item["source"], item.get("source_id"),
                  json.dumps(item["snapshot"], ensure_ascii=False)))

        db.execute("""
            INSERT INTO student_practice_requests(student_id, weak_point_group)
            VALUES (?,?)
        """, (student_id, group_key))

        db.commit()
    except Exception:
        db.rollback()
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
            if item["source"] == SOURCE_BANK and item["source_id"]:
                db.execute("""
                    INSERT OR IGNORE INTO student_bank_question_reviews
                    (student_id, question_id, status, selected_parts)
                    VALUES (?, ?, 'open', '[]')
                """, (student_id, item["source_id"]))
            elif item["source"] == SOURCE_SCHOOL:
                snapshot = json.loads(item["source_json"] or "{}")
                exam_id = snapshot.get("exam_id")
                publication_id = snapshot.get("publication_id")
                source_key = snapshot.get("source_key")
                if exam_id and publication_id and source_key:
                    db.execute("""
                        INSERT INTO student_exam_question_reviews
                        (student_id, exam_id, publication_id, source_key,
                         selected_parts, status)
                        VALUES (?, ?, ?, ?, '[]', 'open')
                        ON CONFLICT(student_id, exam_id, source_key) DO NOTHING
                    """, (student_id, exam_id, publication_id, source_key))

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

    items = db.execute("""
        SELECT * FROM student_practice_items
        WHERE session_id=? ORDER BY item_index
    """, (session_id,)).fetchall()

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
            wrong_list.append({
                "index": item["item_index"],
                "source": item["source"],
                "source_label": snapshot.get("source_label", ""),
                "source_meta": snapshot.get("source_meta", ""),
                "stem_preview": (snapshot.get("stem") or "")[:80],
                "my_answer": item["my_answer"] or "",
                "my_judge": item["my_judge"],
                "answer": snapshot.get("answer", ""),
                "can_add_notebook": item["source"] in (SOURCE_BANK, SOURCE_SCHOOL) and bool(item["source_id"]),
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
