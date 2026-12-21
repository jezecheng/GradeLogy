# -*- coding: utf-8 -*-
"""模拟考试自动批改：逐题调 AI 评分 + 错题本 + 薄弱点写入。

触发时机：submit_session 之后由路由层同步调用 grade_exam_session()。
对学生的每道作答（文本或图片占位）调用 student_practice_grader.grade_answer，
verdict 不是 correct 的自动加入错题本，并把题目标签同步为薄弱点。

图片作答的降级策略：若学生只上传了图片没写文字，把"学生上传了 N 张答题图片"
作为 student_answer 调 grader，AI 会返回 uncertain，后续可由教师复核。
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any

from utilities import system_bank as bank
from utilities.student_practice_grader import grade_answer

log = logging.getLogger("gradelogy.system")


def _pick_api_credentials():
    """从全局 llm 配置里挑选可用的 provider。没有就返回 None（跳过批改）。"""
    try:
        from utilities import llm
        default = llm.get_default_provider()
    except Exception:
        return None
    if not default:
        return None
    api_url = (default.get("api_url") or "").strip()
    api_key = (default.get("api_key") or "").strip()
    model = (default.get("model") or "").strip()
    if not api_url or not api_key or not model:
        return None
    return {"api_url": api_url, "api_key": api_key, "model": model}


def _build_question_for_grader(db, paper_source, paper_id, snapshot_json, question_index):
    """从 system_bank question_json 里提取 grader 所需的最小字段。

    grader 要求: title, question_type, stem, answer, solution （全部 str）。
    同时顺带返回母题级标签集合。
    """
    try:
        snap = json.loads(snapshot_json or "{}") if isinstance(snapshot_json, str) else (snapshot_json or {})
    except (TypeError, ValueError):
        snap = {}

    # 取 system_bank 的完整题目结构（带 answer/solution/tags）
    question_json = None
    tags = []
    question_type = "text"

    if paper_source == "system_bank":
        row = db.execute(
            "SELECT question_json FROM system_bank_questions WHERE paper_id=? AND ordinal=?",
            (paper_id, question_index)).fetchone()
        if row and row["question_json"]:
            try:
                question_json = json.loads(row["question_json"])
            except (TypeError, ValueError):
                question_json = None
    elif paper_source == "school_exam":
        # 校内考试的 publications 里可能没有标准答案 —— 那就算了
        question_json = None

    # 递归收集所有 stem / answer / solution / tags
    stems = []
    answers = []
    solutions = []
    collected_tags = []

    def _walk(node, depth=0):
        if not isinstance(node, dict):
            return
        stem = str(node.get("stem") or "").strip()
        ans = str(node.get("answer") or "").strip()
        sol = str(node.get("solution") or node.get("analysis") or "").strip()
        if stem and depth <= 1:
            stems.append(stem)
        if ans:
            answers.append(ans)
        if sol:
            solutions.append(sol)
        for t in (node.get("tags") or []):
            if isinstance(t, str) and t.strip():
                collected_tags.append(t.strip())
        for t in (node.get("method_tags") or []):
            if isinstance(t, str) and t.strip():
                collected_tags.append(t.strip())
        qt = node.get("question_type") or node.get("type")
        if isinstance(qt, str) and qt.strip():
            nonlocal question_type
            question_type = qt.strip()
        for sub in (node.get("subquestions") or node.get("parts") or []):
            _walk(sub, depth + 1)

    if question_json:
        _walk(question_json)
    else:
        # 只有 snapshot
        _walk(snap)

    title = snap.get("question_no") or f"第{question_index}题"
    stem_joined = "\n\n".join(stems).strip() or snap.get("stem") or ""
    answer_joined = "\n\n".join(answers).strip()
    solution_joined = "\n\n".join(solutions).strip()

    return {
        "question_for_grader": {
            "title": title,
            "question_type": question_type,
            "stem": stem_joined[:8000],
            "answer": answer_joined[:2000],
            "solution": solution_joined[:4000],
        },
        "tags": list(dict.fromkeys(collected_tags))[:50],
        "has_reference_answer": bool(answer_joined),
    }


def _student_answer_text(answer_row):
    """把学生作答（文本 + 图片数量）压缩成一段给 grader 的文本。"""
    text = (answer_row.get("answer_text") or "").strip()
    try:
        imgs = json.loads(answer_row.get("answer_images_json") or "[]")
    except (TypeError, ValueError):
        imgs = []
    n_img = len(imgs)

    if text and n_img:
        return text + f"\n\n（学生另外上传了 {n_img} 张答题图片作为补充）"
    if text:
        return text
    if n_img:
        return f"（学生上传了 {n_img} 张答题图片作为作答，请仅根据图片数量和题干推断，如无法可靠判断请返回 uncertain）"
    return ""


# ---------- 错题本写入 ----------

def _ensure_course_for_subject(db, student_id, subject):
    """找到学生已选的同科目课程（第一个匹配）。"""
    if not subject:
        return None
    row = db.execute(
        "SELECT c.id FROM courses c JOIN enrollments e ON e.course_id=c.id "
        "WHERE e.student_id=? AND c.subject=? LIMIT 1",
        (student_id, subject)).fetchone()
    return row["id"] if row else None


def _write_wrong_book_bank(db, student_id, question_id):
    """加入系统题库错题本（student_bank_question_reviews）。"""
    db.execute(
        "INSERT OR IGNORE INTO student_bank_question_reviews "
        "(student_id, question_id, status, selected_parts) "
        "VALUES (?, ?, 'open', '[]')",
        (student_id, question_id))


def _write_weak_points(db, student_id, course_id, tags, verdict):
    """把题目标签同步为薄弱点（student_weak_points）—— 增量计数。

    对齐 app.py:1912-1915 的作业批阅薄弱点增量策略：
      correct           → right_count+1,  total_count+1, right_streak+=1
      partially_correct → partial_count+1, total_count+1, right_streak=0
      incorrect         → wrong_count+1,   total_count+1, right_streak=0
      uncertain         → total_count+1（只算暴露一次，不记对错）

    新建行时用 +1 初始化；已存在行时累加到现有计数。
    """
    if not course_id or not tags:
        return
    if verdict not in ("correct", "partially_correct", "incorrect", "uncertain"):
        return
    d_wrong = 1 if verdict == "incorrect" else 0
    d_partial = 1 if verdict == "partially_correct" else 0
    d_right = 1 if verdict == "correct" else 0
    d_total = 1
    streak_sql = "right_streak+1" if verdict == "correct" else "0"

    for tag in tags[:20]:
        tag = tag.strip()
        if not tag:
            continue
        existing = db.execute(
            "SELECT id FROM student_weak_points "
            "WHERE student_id=? AND course_id=? AND tag=?",
            (student_id, course_id, tag)).fetchone()
        if existing:
            db.execute(
                "UPDATE student_weak_points SET "
                "wrong_count=wrong_count+?, partial_count=partial_count+?, "
                "right_count=right_count+?, total_count=total_count+?, "
                "right_streak=%s, "
                "source_submission_id=0, node_name=?, updated_at=CURRENT_TIMESTAMP "
                "WHERE id=?" % streak_sql,
                (d_wrong, d_partial, d_right, d_total, tag, existing["id"]))
        else:
            db.execute(
                "INSERT INTO student_weak_points "
                "(student_id,course_id,graph_id,node_id,tag,node_name,definition,"
                "source_submission_id,status,status_lecture_id,"
                "wrong_count,partial_count,right_count,total_count,right_streak) "
                "VALUES(?, ?, 0, 0, ?, ?, '', 0, 'weak', 0, ?, ?, ?, ?, ?)",
                (student_id, course_id, tag, tag,
                 d_wrong, d_partial, d_right, d_total,
                 1 if verdict == "correct" else 0))


def _ensure_exam_publication(db, exam_id):
    """找到该考试的学生可见 publication。优先 visibility='students'，其次 'student'。"""
    pub = db.execute(
        "SELECT id FROM exam_publications "
        "WHERE exam_id=? AND visibility='students' ORDER BY id DESC LIMIT 1",
        (exam_id,)).fetchone()
    if pub:
        return pub["id"]
    pub = db.execute(
        "SELECT id FROM exam_publications "
        "WHERE exam_id=? AND visibility='student' ORDER BY id DESC LIMIT 1",
        (exam_id,)).fetchone()
    if pub:
        return pub["id"]
    return None


def _write_exam_wrong_book(db, student_id, exam_id, publication_id, source_key):
    """加入校内真题错题本（student_exam_question_reviews）。

    对齐 school_exams.save_selection 的字段约定：
    (student_id, exam_id, publication_id, source_key, selected_parts, status, revision)
    """
    if not exam_id or not source_key:
        return False
    try:
        db.execute(
            "INSERT OR IGNORE INTO student_exam_question_reviews "
            "(student_id, exam_id, publication_id, source_key, selected_parts, status, revision) "
            "VALUES (?, ?, ?, ?, '[]', 'open', 0)",
            (student_id, exam_id, publication_id or 0, source_key))
        return True
    except Exception:
        return False


# ---------- 主入口 ----------

def grade_exam_session(db, session_id, student_id, *, usage_hook=None):
    """为一场已提交的模拟考试同步批改每道作答。

    返回 {
        "graded": N, "skipped": N, "failed": N,
        "wrong_book_added": N, "weak_points_tags": [str],
        "total_elapsed_ms": N
    }
    """
    started = time.time()

    session = db.execute(
        "SELECT * FROM student_exam_sessions WHERE id=? AND student_id=?",
        (session_id, student_id)).fetchone()
    if not session:
        raise PermissionError("会话不存在")
    if session["status"] in ("draft", "active", "paused"):
        raise ValueError("考试尚未交卷，不能批改")

    creds = _pick_api_credentials()
    if creds is None:
        log.warning("[student_exam] 未配置 LLM provider，跳过 session=%d 的自动批改", session_id)
        return {"graded": 0, "skipped": 0, "failed": 0,
                "wrong_book_added": 0, "weak_points_tags": [],
                "total_elapsed_ms": int((time.time() - started) * 1000),
                "skipped_reason": "no_provider"}

    answers = list(db.execute(
        "SELECT * FROM student_exam_answers WHERE session_id=? ORDER BY question_index ASC",
        (session_id,)))
    answers = [dict(a) for a in answers]  # sqlite3.Row → dict

    course_id = _ensure_course_for_subject(db, student_id, session["subject"])

    graded = 0
    skipped = 0
    failed = 0
    wrong_book_added = 0
    weak_tags = []

    for ans in answers:
        q_idx = ans["question_index"]
        try:
            student_text = _student_answer_text(ans)
            if not student_text.strip():
                # 完全没作答：跳过批改，标记 skipped
                db.execute(
                    "INSERT OR IGNORE INTO student_exam_gradings "
                    "(session_id, question_index, status, tags_json, graded_at) "
                    "VALUES (?, ?, 'skipped', '[]', CURRENT_TIMESTAMP)",
                    (session_id, q_idx))
                skipped += 1
                # 学生自己标了 ❓ 但没作答，这种情况少见，仍进错题本
                if ans.get("status") == "uncertain":
                    if session["paper_source"] == "system_bank":
                        src_key = ans["source_key"]
                        q_row = db.execute(
                            "SELECT id FROM system_bank_questions WHERE paper_id=? AND source_key=?",
                            (session["paper_id"], src_key)).fetchone()
                        if q_row:
                            _write_wrong_book_bank(db, student_id, q_row["id"])
                            wrong_book_added += 1
                    elif session["paper_source"] == "school_exam":
                        pub_id = _ensure_exam_publication(db, session["paper_id"])
                        if _write_exam_wrong_book(db, student_id, session["paper_id"], pub_id, ans["source_key"]):
                            wrong_book_added += 1
                continue

            meta = _build_question_for_grader(
                db, session["paper_source"], session["paper_id"],
                ans["snapshot_json"], q_idx)

            grading_kwargs = {}
            # 没有参考答案就没法判对错
            if not meta["has_reference_answer"]:
                db.execute(
                    "INSERT OR IGNORE INTO student_exam_gradings "
                    "(session_id, question_index, status, verdict, confidence, feedback, "
                    "matched_points_json, missed_points_json, possible_error, tags_json, graded_at) "
                    "VALUES (?, ?, 'skipped', 'uncertain', 0, '该题暂无参考答案，无法自动批改。', "
                    "'[]', '[]', '', ?, CURRENT_TIMESTAMP)",
                    (session_id, q_idx, json.dumps(meta["tags"], ensure_ascii=False)))
                skipped += 1
                # 学生自己标记了 ❓ 的题，即使 AI 没法判分也要进错题本
                if ans.get("status") == "uncertain":
                    if session["paper_source"] == "system_bank":
                        src_key = ans["source_key"]
                        q_row = db.execute(
                            "SELECT id FROM system_bank_questions WHERE paper_id=? AND source_key=?",
                            (session["paper_id"], src_key)).fetchone()
                        if q_row:
                            _write_wrong_book_bank(db, student_id, q_row["id"])
                            wrong_book_added += 1
                    elif session["paper_source"] == "school_exam":
                        pub_id = _ensure_exam_publication(db, session["paper_id"])
                        if _write_exam_wrong_book(db, student_id, session["paper_id"], pub_id, ans["source_key"]):
                            wrong_book_added += 1
                continue

            grade, err = grade_answer(
                meta["question_for_grader"],
                student_text,
                creds["api_url"], creds["api_key"], creds["model"],
                usage_hook=usage_hook)

            now_str = time.strftime("%Y-%m-%d %H:%M:%S")

            if err or not grade:
                db.execute(
                    "INSERT OR IGNORE INTO student_exam_gradings "
                    "(session_id, question_index, status, error, tags_json, model_used, graded_at) "
                    "VALUES (?, ?, 'failed', ?, ?, ?, ?)",
                    (session_id, q_idx, (err or "未知错误")[:500],
                     json.dumps(meta["tags"], ensure_ascii=False), creds["model"], now_str))
                failed += 1
                continue

            db.execute(
                "INSERT OR IGNORE INTO student_exam_gradings "
                "(session_id, question_index, status, verdict, score, max_score, confidence, "
                "feedback, matched_points_json, missed_points_json, possible_error, "
                "tags_json, model_used, image_used, graded_at) "
                "VALUES (?, ?, 'done', ?, NULL, 100, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, q_idx,
                 grade.get("verdict"),
                 float(grade.get("confidence") or 0),
                 (grade.get("feedback") or "")[:1500],
                 json.dumps(grade.get("matched_points") or [], ensure_ascii=False),
                 json.dumps(grade.get("missed_points") or [], ensure_ascii=False),
                 (grade.get("possible_error") or "")[:800],
                 json.dumps(meta["tags"], ensure_ascii=False),
                 creds["model"],
                 1 if ans.get("answer_images_json") and json.loads(ans["answer_images_json"] or "[]") else 0,
                 now_str))

            graded += 1

            # ==== 错题本写入 + 薄弱点增量 ====
            verdict = grade.get("verdict")
            # 1) system_bank 来源：只有判了 incorrect / partially_correct 才进错题本
            if session["paper_source"] == "system_bank":
                if verdict in ("incorrect", "partially_correct"):
                    src_key = ans["source_key"]
                    q_row = db.execute(
                        "SELECT id FROM system_bank_questions WHERE paper_id=? AND source_key=?",
                        (session["paper_id"], src_key)).fetchone()
                    if q_row:
                        _write_wrong_book_bank(db, student_id, q_row["id"])
                        wrong_book_added += 1
                # 不管对错都累加薄弱点计数（correct 也记 right_count）
                _write_weak_points(db, student_id, course_id, meta["tags"], verdict)

            # 2) school_exam 来源：AI 没有参考答案就走 skipped，但学生自己标过 ❓ 的
            #    我们在 skipped 分支里单独处理
            elif session["paper_source"] == "school_exam":
                # AI 能判对错时，wrong 进 exam 错题本 + 薄弱点累加
                if verdict in ("incorrect", "partially_correct"):
                    pub_id = _ensure_exam_publication(db, session["paper_id"])
                    if _write_exam_wrong_book(db, student_id, session["paper_id"], pub_id, ans["source_key"]):
                        wrong_book_added += 1
                # 薄弱点照常（需要考试来源题目带 tags，但校内 exams 通常没有标签，
                # 所以 meta["tags"] 大概率空列表，这里会自动跳过）
                _write_weak_points(db, student_id, course_id, meta["tags"], verdict)

            if verdict:
                for t in meta["tags"]:
                    if t not in weak_tags:
                        weak_tags.append(t)

        except Exception as exc:
            log.exception("[student_exam] 批改失败 session=%d q=%d: %s", session_id, q_idx, exc)
            db.execute(
                "INSERT OR IGNORE INTO student_exam_gradings "
                "(session_id, question_index, status, error, graded_at) "
                "VALUES (?, ?, 'failed', ?, CURRENT_TIMESTAMP)",
                (session_id, q_idx, str(exc)[:500]))
            failed += 1

    db.commit()

    elapsed_ms = int((time.time() - started) * 1000)
    log.info("[student_exam] session=%d 批改完成 graded=%d skipped=%d failed=%d wrong_book=%d weak_tags=%d elapsed=%dms",
             session_id, graded, skipped, failed, wrong_book_added, len(weak_tags), elapsed_ms)

    return {
        "graded": graded,
        "skipped": skipped,
        "failed": failed,
        "wrong_book_added": wrong_book_added,
        "weak_points_tags": weak_tags,
        "total_elapsed_ms": elapsed_ms,
    }


def get_session_gradings(db, session_id, student_id):
    """返回一场考试的全部批改结果（含统计）。"""
    session = db.execute(
        "SELECT * FROM student_exam_sessions WHERE id=? AND student_id=?",
        (session_id, student_id)).fetchone()
    if not session:
        return None
    gradings = list(db.execute(
        "SELECT * FROM student_exam_gradings WHERE session_id=? ORDER BY question_index ASC",
        (session_id,)))
    total = session["total_questions"]
    done = sum(1 for g in gradings if g["status"] == "done")
    failed = sum(1 for g in gradings if g["status"] == "failed")
    skipped = sum(1 for g in gradings if g["status"] == "skipped")
    correct = sum(1 for g in gradings if g["status"] == "done" and g["verdict"] == "correct")
    partial = sum(1 for g in gradings if g["status"] == "done" and g["verdict"] == "partially_correct")
    wrong = sum(1 for g in gradings if g["status"] == "done" and g["verdict"] == "incorrect")
    uncertain = sum(1 for g in gradings if g["status"] == "done" and g["verdict"] == "uncertain")
    return {
        "gradings": [dict(g) for g in gradings],
        "stats": {
            "total": total,
            "done": done, "failed": failed, "skipped": skipped,
            "correct": correct, "partially_correct": partial,
            "incorrect": wrong, "uncertain": uncertain,
            "progress_pct": round(done / max(1, total) * 100),
        },
    }


def grading_status(db, session_id, student_id):
    """判断一场考试的批改状态（patching helper）。"""
    info = get_session_gradings(db, session_id, student_id)
    if not info:
        return None
    st = info["stats"]
    if st["done"] + st["skipped"] + st["failed"] == st["total"]:
        return "done"
    if st["done"] + st["skipped"] + st["failed"] == 0:
        return "not_started"
    return "in_progress"
