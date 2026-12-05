"""考试逐题分数的可追溯标签判定与幂等薄弱点统计；不调用 AI。"""
from __future__ import annotations

import logging
from .exam_import import ScorecardError, normalize_source_no_map, question_number, score_value
from . import tags as tag_utils

log = logging.getLogger(__name__)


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
