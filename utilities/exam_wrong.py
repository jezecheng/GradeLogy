"""小分表导入后的错题本 / 薄弱点生成。

逐题分数 → 查找 scope 里的 tags → 写入 student_weak_points。
与 AI 批改链路解耦：小分表导入的分数是老师手动录入，不需要调 AI。
"""
from __future__ import annotations

import json
import logging
from typing import Optional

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

    if not per_question_scores:
        return result

    # --- 1. 构建 scope key → 题目元数据（tags, method_tags, full_score）的快速查表 ---
    key_meta = _build_key_meta(scope_candidates)

    # --- 2. 构建小分表题号 → 目标满分的估算 ---
    # 先用 scope 里每道题的 full_score，如果拿不到，按 67 题等权重摊分
    num_questions = len(source_no_map) if source_no_map else max(len(per_question_scores), 1)
    default_per_q_max = round(exam_full_score / max(num_questions, 1), 2)

    # --- 3. 逐题判断对错并写薄弱点 ---
    for q_num_str, score in per_question_scores.items():
        q_num = int(q_num_str) if str(q_num_str).isdigit() else None
        if q_num is None:
            result["skipped"] += 1
            continue

        result["total_questions"] += 1

        # 从 source_no_map 拿到 scope key 和题目元信息
        sn_info = source_no_map.get(q_num) if source_no_map else None
        if not sn_info:
            result["skipped"] += 1
            continue

        # 听力题跳过（is_listening=True）
        if sn_info.get("is_listening"):
            result["skipped"] += 1
            continue

        scope_key = sn_info["key"]
        meta = key_meta.get(scope_key, {})
        q_full_score = meta.get("full_score") or default_per_q_max

        # 判断：score == 0 → 全错；0 < score < full → 部分对；score == full → 全对
        try:
            score = float(score)
            q_full_score = float(q_full_score)
        except (TypeError, ValueError):
            result["skipped"] += 1
            continue

        if score >= q_full_score - 0.001:
            # 全对 → right_count++
            log.debug(f"  ✅ 题号 {q_num} ({scope_key}) 全对")
            _increment_counts(database, student_id, course_id, meta.get("tags", []),
                              right=1, graph_id=0)
            continue

        if score == 0:
            # 全错 → wrong_count++
            result["wrong"] += 1
            _increment_counts(database, student_id, course_id, meta.get("tags", []),
                              wrong=1, graph_id=0)
            log.debug(f"  ❌ 题号 {q_num} ({scope_key}) 全错 score=0 tags={meta.get('tags', [])}")
        else:
            # 部分对 → partial_count++
            result["partial"] += 1
            _increment_counts(database, student_id, course_id, meta.get("tags", []),
                              partial=1, graph_id=0)
            log.debug(f"  ⚠️ 题号 {q_num} ({scope_key}) 部分对 score={score}/{q_full_score}")

        # 记录 method_tags 也一起作为薄弱点（方法层面的薄弱）
        for mt in meta.get("method_tags", []):
            _increment_counts(database, student_id, course_id, [mt],
                              wrong=1, graph_id=0)

        # 汇总 unmatched（scope 里没 tags 的题）
        if not meta.get("tags") and not meta.get("method_tags"):
            result["unmatched"].append(q_num)

        result["tags_written"].extend(meta.get("tags", []))

    return result


def _build_key_meta(scope_candidates: list) -> dict:
    """从 scope_candidates 构建 {scope_key: {tags, method_tags, full_score}} 快速查表。"""
    meta = {}

    def _enter(key, item):
        tags = item.get("tags") or item.get("analysis", {}).get("tags", [])
        mts = item.get("method_tags") or item.get("analysis", {}).get("method_tags", [])
        full_score = (item.get("full_score")
                      or item.get("analysis", {}).get("full_score")
                      or item.get("max_score")
                      or item.get("analysis", {}).get("max_score"))
        meta[key] = {
            "tags": [t for t in tags if t],
            "method_tags": [t for t in mts if t],
            "full_score": float(full_score) if full_score else None,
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


def _increment_counts(
    database, student_id, course_id, tags,
    wrong=0, partial=0, right=0, graph_id=0, node_id=0,
):
    """对每个 tag：UPSERT student_weak_points 并累加减。"""
    if not tags:
        return

    now = "CURRENT_TIMESTAMP"

    for tag in tags:
        tag_clean = str(tag).strip()
        if not tag_clean:
            continue

        existing = database.execute(
            "SELECT id, wrong_count, partial_count, right_count, total_count, status "
            "FROM student_weak_points WHERE student_id=? AND course_id=? AND tag=?",
            (student_id, course_id, tag_clean),
        ).fetchone()

        if existing:
            new_wrong = (existing["wrong_count"] or 0) + wrong
            new_partial = (existing["partial_count"] or 0) + partial
            new_right = (existing["right_count"] or 0) + right
            new_total = (existing["total_count"] or 0) + wrong + partial + right
            # 状态保持 "weak" 除非 right_streak >= 3 被自动收敛（AI 批改链路里处理）
            database.execute(
                "UPDATE student_weak_points SET wrong_count=?, partial_count=?, "
                "right_count=?, total_count=?, last_seen_at=CURRENT_TIMESTAMP "
                "WHERE id=?",
                (new_wrong, new_partial, new_right, new_total, existing["id"]),
            )
        else:
            database.execute(
                "INSERT INTO student_weak_points"
                "(student_id, course_id, graph_id, node_id, tag, node_name, status,"
                " wrong_count, partial_count, right_count, total_count, created_at, updated_at)"
                " VALUES(?, ?, ?, ?, ?, ?, 'weak', ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
                (student_id, course_id, graph_id, node_id, tag_clean, tag_clean,
                 wrong, partial, right, wrong + partial + right),
            )
