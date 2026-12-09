"""考试逐题分数的可追溯标签判定与幂等薄弱点统计；不调用 AI。"""
from __future__ import annotations

import logging
import statistics
from .exam_import import ScorecardError, normalize_source_no_map, question_number, score_value
from . import tags as tag_utils

log = logging.getLogger(__name__)


def build_exam_score_matrix(
    exam: dict,
    students: list,   # 每行 dict: student_id, display_name, student_no, score, score_status, per_question_scores
    scope_candidates: list,
    source_no_map=None,
) -> dict:
    """按 scope 顺序生成「学生 × 题目」矩阵 + 班级统计。

    不依赖小分表题号的 source_no_map：若 exam.source_no_map 缺失（只靠解构没持久化题号映射），
    会用 scope_candidates 的自然顺序给每道子题分配连续编号 1..N，让小分表里
    {"1": 1, "2": 0, ...} 的 per_question 能自动对上 scope_key。

    返回 dict 供模板渲染：
      columns: [{"num": 1, "key": "q0.1", "no": "1.1", "full_score": 4.5,
                 "stem_preview": "某化学实验...",
                 "class_stats": {"attempted": 32, "full_correct": 20, "partial": 6, "wrong": 6,
                                 "mean": 3.2, "correct_rate": 0.62, "full_rate": 0.62,
                                 "std_dev": 1.1}}]
      rows: [{"student_id": 69, "display_name": "于恒源", "student_no": "41231034",
              "total": 47.0, "status": "recorded",
              "cells": {"1": {"score": 1.0, "verdict": "对"}, ...}}]
      summary: {"students": 34, "columns": 31,
                "total_mean": 41.2, "total_median": 42.0, "total_std": 5.1,
                "score_range": [31, 49]}
    """
    # 兜底：传入的 exam 可能是 sqlite3.Row
    if hasattr(exam, "keys") and not isinstance(exam, dict):
        exam = dict(exam)
    # 1) 先拿到 source_no_map：exam.source_no_map 优先，缺了就按 scope 顺序构建
    if source_no_map is None:
        source_no_map = normalize_source_no_map(exam.get("source_no_map"))
    else:
        source_no_map = dict(source_no_map)
    if not source_no_map and scope_candidates:
        from .exam_import import build_source_no_map_from_scope
        source_no_map = build_source_no_map_from_scope(scope_candidates)

    if not source_no_map or not scope_candidates:
        # 没有 scope 或没有映射 → 回退：只保留有逐题分的题
        return {"columns": [], "rows": students, "summary": {
            "students": len(students), "columns": 0, "fallback": True}}

    key_meta = _build_key_meta(scope_candidates)
    try:
        full_exam = score_value(exam.get("full_score")) or 100.0
    except ScorecardError:
        full_exam = 100.0
    default_per_q_max = full_exam / max(len(source_no_map), 1)

    # 2) 构建列：按 source_no_map 题号升序
    columns = []
    for q_num in sorted(source_no_map.keys()):
        info = source_no_map[q_num]
        scope_key = info.get("key")
        meta = key_meta.get(scope_key) or {}
        cols_entry = {
            "num": q_num,
            "key": scope_key,
            "no": str(info.get("no") or info.get("source_no") or q_num),
            "full_score": meta.get("full_score") or default_per_q_max,
            "stem_preview": (meta.get("content") or {}).get("stem", "")[:60] if isinstance(meta.get("content"), dict) else "",
            "class_stats": {"attempted": 0, "full_correct": 0, "partial": 0, "wrong": 0,
                            "mean": 0.0, "correct_rate": 0.0, "full_rate": 0.0, "std_dev": 0.0},
        }
        columns.append(cols_entry)

    q_full_by_num = {c["num"]: c["full_score"] for c in columns}

    # 3) 填充每生每单元格
    rows_out = []
    total_scores = []
    for student in students:
        sid = student.get("student_id") or student.get("id")
        status = student.get("status") or student.get("score_status") or "pending"
        try:
            total = score_value(student.get("score"))
        except ScorecardError:
            total = None
        raw_per = student.get("per_question_scores") or {}
        # exam_scores.per_question_scores 的格式是 {"total": x, "per": {"1": 1, ...}} 或直接 {"1": 1, ...}
        per = raw_per.get("per") if isinstance(raw_per, dict) and "per" in raw_per else raw_per
        cells = {}
        for col in columns:
            qn = str(col["num"])
            try:
                sc = score_value(per.get(qn)) if isinstance(per, dict) else None
            except ScorecardError:
                sc = None
            qfull = col["full_score"]
            if sc is None or sc < 0:
                verdict = "—"
            elif sc >= qfull - 0.001:
                verdict = "对"
            elif sc == 0:
                verdict = "错"
            else:
                verdict = "半对"
            cells[qn] = {"score": sc, "verdict": verdict}
        rows_out.append({
            "student_id": sid,
            "display_name": student.get("display_name") or student.get("name") or "",
            "student_no": student.get("student_no") or "",
            "total": total,
            "status": status,
            "cells": cells,
        })
        if total is not None and status != "absent":
            total_scores.append(total)

    # 4) 班级统计（每题）
    for col in columns:
        qn = str(col["num"])
        qfull = col["full_score"]
        values, full_correct, partial, wrong, attempted = [], 0, 0, 0, 0
        for row in rows_out:
            cell = row["cells"].get(qn, {})
            sc = cell.get("score")
            if sc is None or row["status"] == "absent":
                continue
            attempted += 1
            values.append(sc)
            if sc >= qfull - 0.001:
                full_correct += 1
            elif sc == 0:
                wrong += 1
            else:
                partial += 1
        col["class_stats"] = {
            "attempted": attempted,
            "full_correct": full_correct,
            "partial": partial,
            "wrong": wrong,
            "mean": round(sum(values) / attempted, 2) if attempted else 0.0,
            "full_rate": round(full_correct / attempted, 3) if attempted else 0.0,
            "correct_rate": round((full_correct + partial) / attempted, 3) if attempted else 0.0,
            "std_dev": round(statistics.pstdev(values), 2) if attempted > 1 else 0.0,
        }

    # 5) 总分汇总
    present_question_students = sum(
        1 for row in rows_out
        if row["status"] != "absent"
        and any(cell["score"] is not None for cell in row["cells"].values())
    )
    summary = {
        "students": len(rows_out),
        "columns": len(columns),
        "present_students": present_question_students,
        "total_score_students": len(total_scores),
        "total_mean": round(sum(total_scores) / len(total_scores), 2) if total_scores else 0.0,
        "total_median": round(statistics.median(total_scores), 2) if total_scores else 0.0,
        "total_std": round(statistics.pstdev(total_scores), 2) if len(total_scores) > 1 else 0.0,
        "score_range": [round(min(total_scores), 1), round(max(total_scores), 1)] if total_scores else [0, 0],
    }
    return {"columns": columns, "rows": rows_out, "summary": summary}



def emit_scorecard_wrong_question_cards(
    database,
    exam_id: int,
    course_id: int,
    student_id: int,
    per_question_scores: dict,
    source_no_map: dict,
    scope_candidates: list,
    subject: str,
    exam_title: str = "",
    exam_full_score: float = 100.0,
) -> dict:
    """把小分表里错/半对的题目落进 student_manual_wrong_questions 错题卡。

    教师批量导入小分表后，老路径 generate_wrong_points_from_scorecard 写的是
    exam_tag_results + student_weak_points（标签薄弱点）；但统一错题本页面读的是
    question_corrections / system_bank_reviews / school_publication_reviews /
    student_manual_wrong_questions。为了让学生立刻在错题本看到本次小分表的错题，
    这里按 scope_key 拉题干/答案/解析写成 manual 卡。

    幂等键: (student_id, course_id, source_no) 中 source_no 形如 ``"exam:{eid}:{qnum}"``；
    同时会把本次分数为"对"的同 source_no 记录置为 dismissed。
    """
    result = {"written": 0, "dismissed": 0, "skipped": 0}
    scores = per_question_scores or {}
    if not scores:
        return result
    key_meta = _build_key_meta(scope_candidates)
    try:
        full = score_value(exam_full_score) or 100.0
    except ScorecardError:
        full = 100.0
    num_questions = len(source_no_map) or max(len(scores), 1)
    default_per_q_max = full / num_questions

    rows_to_upsert = []   # (source_no, key, stem, answer, solution, subject)
    source_nos_this_run = []
    for q_num_str, raw_score in scores.items():
        q_num = question_number(q_num_str)
        if q_num is None:
            result["skipped"] += 1
            continue
        sn_info = source_no_map.get(q_num)
        if not sn_info or sn_info.get("is_listening"):
            result["skipped"] += 1
            continue
        scope_key = sn_info["key"]
        meta = key_meta.get(scope_key)
        if meta is None:
            result["skipped"] += 1
            continue
        try:
            score = score_value(raw_score)
        except ScorecardError:
            result["skipped"] += 1
            continue
        if score is None:
            result["skipped"] += 1
            continue
        q_full = meta["full_score"] or default_per_q_max
        if score >= q_full - 0.001:
            # 做对了：本次不写卡，并把旧卡置 dismissed
            source_no = f"exam:{exam_id}:{q_num}"
            source_nos_this_run.append(source_no)
            database.execute(
                "UPDATE student_manual_wrong_questions SET dismissed=1,updated_at=CURRENT_TIMESTAMP "
                "WHERE student_id=? AND course_id=? AND subject=? AND source_no=?",
                (student_id, course_id, subject, source_no))
            continue
        # 错 / 半对：写卡
        source_no = f"exam:{exam_id}:{q_num}"
        source_nos_this_run.append(source_no)
        content = meta.get("content") or {}
        analysis = content.get("analysis") if isinstance(content, dict) else {}
        stem = (content.get("stem") if isinstance(content, dict) else "") or ""
        answer = (content.get("answer") if isinstance(content, dict) else "") or ""
        if not stem and isinstance(content, dict):
            stem = content.get("question") or content.get("text") or ""
        if isinstance(analysis, dict):
            solution = analysis.get("solution") or analysis.get("analysis") or ""
        else:
            solution = ""
        if exam_title:
            stem_header = f"【{exam_title} 第{q_num}题】"
        else:
            stem_header = f"【校内考试第{q_num}题】"
        rows_to_upsert.append((source_no, scope_key, stem_header + "\n" + stem, answer, solution))

    if not rows_to_upsert:
        return result

    if not database.in_transaction:
        database.execute("BEGIN")
    database.execute("SAVEPOINT scorecard_wrong_cards")
    try:
        for source_no, scope_key, stem, answer, solution in rows_to_upsert:
            existing = database.execute(
                "SELECT id FROM student_manual_wrong_questions "
                "WHERE student_id=? AND course_id=? AND subject=? AND source_no=?",
                (student_id, course_id, subject, source_no)).fetchone()
            if existing:
                database.execute(
                    "UPDATE student_manual_wrong_questions SET stem=?, answer=?, solution=?, "
                    "dismissed=0, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (stem, answer, solution, existing["id"]))
            else:
                database.execute(
                    "INSERT INTO student_manual_wrong_questions("
                    "student_id,course_id,subject,source_no,stem,answer,solution,status) "
                    "VALUES(?,?,?,?,?,?,?,'open')",
                    (student_id, course_id, subject, source_no, stem, answer, solution))
            result["written"] += 1
        # 同考试其他题号没出现在本次小分表的不动（可能是缺考/未录）
        database.execute("RELEASE SAVEPOINT scorecard_wrong_cards")
    except Exception:
        database.execute("ROLLBACK TO SAVEPOINT scorecard_wrong_cards")
        database.execute("RELEASE SAVEPOINT scorecard_wrong_cards")
        raise
    return result



def generate_wrong_points_from_scorecard(
    database,
    exam_id: int,
    course_id: int,
    student_id: int,
    per_question_scores: dict,
    source_no_map: dict,
    scope_candidates: list,
    exam_full_score: float = 100.0,
    subject: str = "",
) -> dict:
    """根据小分表逐题分数，为单个学生生成/更新错题本记录。

    Args:
        database: sqlite3 Connection（已开启 row_factory）
        exam_id: 考试 ID
        course_id: 课程 ID
        student_id: 学生用户 ID
        per_question_scores: {"1": 1, "2": 0, "3": 0.5, ...}  key 是小分表题号(字符串)
        source_no_map: exam.source_no_map 解析后的 dict
        scope_candidates: exams.scope_candidates 解析后的 list
        exam_full_score: 考试满分（用于估算每题权重，若 scope 无 full_score 时）
        subject: 学科（可选，用于未来 subject-specific 标签匹配）

    Returns:
        dict: {"total_questions": N, "wrong": N1, "partial": N2, "skipped": N3, "tags_written": [...], "unmatched": [...]}
    """
    result = {
        "total_questions": 0,
        "wrong": 0,
        "partial": 0,
        "skipped": 0,
        "tags_written": [],
        "unmatched": [],
    }

    if not database.execute(
            "SELECT 1 FROM exams e JOIN enrollments en ON en.course_id=e.course_id "
            "JOIN users u ON u.id=en.student_id AND u.active=1 AND u.role='student' "
            "WHERE e.id=? AND e.course_id=? AND u.id=?",
            (exam_id, course_id, student_id)).fetchone():
        raise ScorecardError("考试或学生选课关系无效")
    source_no_map = normalize_source_no_map(source_no_map)
    key_meta = _build_key_meta(scope_candidates)
    scores = per_question_scores or {}
    num_questions = len(source_no_map) or max(len(scores), 1)
    try:
        full = score_value(exam_full_score) or 100.0
    except ScorecardError:
        full = 100.0
    default_per_q_max = full / num_questions
    rows, seen = [], set()
    for q_num_str, raw_score in scores.items():
        q_num = question_number(q_num_str)
        if q_num is None:
            result["skipped"] += 1
            continue
        if q_num in seen:
            result["skipped"] += 1
            continue
        seen.add(q_num)
        result["total_questions"] += 1
        sn_info = source_no_map.get(q_num)
        if not sn_info or sn_info.get("is_listening"):
            result["skipped"] += 1
            continue
        scope_key = sn_info["key"]
        meta = key_meta.get(scope_key)
        if meta is None:
            result["skipped"] += 1
            continue
        try:
            score = score_value(raw_score)
        except ScorecardError:
            result["skipped"] += 1
            continue
        if score is None:
            result["skipped"] += 1
            continue
        q_full_score = meta["full_score"] or default_per_q_max
        if score >= q_full_score - 0.001:
            verdict = "对"
        elif score == 0:
            verdict = "错"
            result["wrong"] += 1
        else:
            verdict = "半对"
            result["partial"] += 1
        tags = list(dict.fromkeys(meta["tags"] + meta["method_tags"]))
        if not tags:
            result["unmatched"].append(q_num)
        rows.extend((exam_id, student_id, course_id, str(q_num), scope_key, tag, verdict) for tag in tags)
        result["tags_written"].extend(tags)
    old_tags = {row[0] for row in database.execute(
        "SELECT DISTINCT tag FROM exam_tag_results WHERE exam_id=? AND student_id=?", (exam_id, student_id))}
    if not database.in_transaction:
        database.execute("BEGIN")
    database.execute("SAVEPOINT exam_tag_import")
    try:
        database.execute("DELETE FROM exam_tag_results WHERE exam_id=? AND student_id=?", (exam_id, student_id))
        database.executemany(
            "INSERT INTO exam_tag_results(exam_id,student_id,course_id,question_no,question_key,tag,verdict) "
            "VALUES(?,?,?,?,?,?,?)", rows)
        refresh_exam_weak_points(database, course_id, student_id, old_tags | set(result["tags_written"]))
        database.execute("RELEASE SAVEPOINT exam_tag_import")
    except Exception:
        database.execute("ROLLBACK TO SAVEPOINT exam_tag_import")
        database.execute("RELEASE SAVEPOINT exam_tag_import")
        raise
    return result


def _build_key_meta(scope_candidates: list) -> dict:
    """从 scope_candidates 构建 {scope_key: {tags, method_tags, full_score}} 快速查表。"""
    meta = {}

    def _enter(key, item):
        analysis = item.get("analysis") if isinstance(item.get("analysis"), dict) else {}
        tags = item.get("tags") or analysis.get("tags", [])
        mts = item.get("method_tags") or analysis.get("method_tags", [])
        full_score = (item.get("full_score")
                      or analysis.get("full_score")
                      or item.get("max_score")
                      or analysis.get("max_score"))
        try:
            full_score = score_value(full_score)
        except ScorecardError:
            full_score = None
        meta[key] = {
            "tags": _clean_tags(tags),
            "method_tags": _clean_tags(mts),
            "full_score": full_score,
            "content": item,  # 保存原始 scope 项用于拉 stem / answer / solution
        }

    if not scope_candidates:
        return meta

    for parent in scope_candidates:
        # 母题本身（可能没有 key，只有子题有）
        if "key" in parent:
            _enter(parent["key"], parent)
        for sub in parent.get("subquestions") or []:
            if "key" in sub:
                _enter(sub["key"], sub)

    return meta


def _clean_tags(values):
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)):
        return []
    return list(dict.fromkeys(value.strip() for value in values if isinstance(value, str) and value.strip()))


def refresh_exam_weak_points(database, course_id, student_id, tags=None):
    """从讲次/考试来源重新统计，保留学生状态、备注和已有图谱绑定。"""
    lectures = tag_utils.latest_published_attempts(database, student_id, course_id)
    exams = tag_utils.exam_tag_attempts(database, student_id, course_id)
    totals = tag_utils.verdict_tag_totals(lectures + exams)
    if tags is None:
        tags = {tag for attempt in exams for tag in attempt["tags"]}
    latest_source = {}
    for attempt in lectures:
        for tag in attempt["tags"]:
            latest_source[tag] = max(latest_source.get(tag, 0), attempt["submission_id"])
    for tag in tags:
        right, partial, wrong, total = totals.get(tag, [0, 0, 0, 0])
        existing = database.execute(
            "SELECT id,status,total_count "
            "FROM student_weak_points WHERE student_id=? AND course_id=? AND tag=?",
            (student_id, course_id, tag),
        ).fetchone()
        if existing:
            status = existing["status"] if total else "removed"
            if (wrong or partial) and status == "removed" and not existing["total_count"]:
                # 无来源被自动隐藏后，新失分可重新建档；同一次重导不重置手动移除。
                status = "weak"
            database.execute(
                "UPDATE student_weak_points SET wrong_count=?,partial_count=?,right_count=?,total_count=?, "
                "source_submission_id=?,status=?,last_seen_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (wrong, partial, right, total, latest_source.get(tag, 0),
                 status, existing["id"]),
            )
        elif wrong or partial:
            database.execute(
                "INSERT INTO student_weak_points(student_id,course_id,tag,node_name,status,wrong_count, "
                "partial_count,right_count,total_count,source_submission_id) VALUES(?,?,?,?,'weak',?,?,?,?,?)",
                (student_id, course_id, tag, tag, wrong, partial, right, total, latest_source.get(tag, 0)),
            )


def clear_exam_results(database, exam_id, student_id=None):
    """缺考/待录入/删除时撤销该考试贡献，不动其他考试或讲次。"""
    where, params = "exam_id=?", [exam_id]
    if student_id is not None:
        where += " AND student_id=?"
        params.append(student_id)
    affected = {}
    for row in database.execute(f"SELECT course_id,student_id,tag FROM exam_tag_results WHERE {where}", params):
        affected.setdefault((row["course_id"], row["student_id"]), set()).add(row["tag"])
    database.execute(f"DELETE FROM exam_tag_results WHERE {where}", params)
    for (course_id, uid), tags in affected.items():
        refresh_exam_weak_points(database, course_id, uid, tags)
