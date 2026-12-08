"""班级考试评价报告（纯统计版，不调 AI）。

所有推论均来自系统里已落库的原始数据：
  - exams.scope_candidates（每题题干 stem / 答案 answer / 解析 analysis.solution / tags /
    method_tags / full_score / analysis.difficulty）
  - exam_scores.per_question_scores（每位学生每道题的得分）
  - exam_tag_results（每学生每题每 tag 的 verdict：对/半对/错）
  - enrollments（选课学生数、缺考名单）

绝不臆测：报告里每一个结论在输入数据里都有对应的计数或计算可回溯。
AI 润色是**可选增强**——把下方 json 翻译成中文、串成段落；如果 AI 接口失败，
直接把纯统计版返回给模板，模板自己渲染 Markdown 表格。
"""
from __future__ import annotations

import json
import math
import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo


def _num(value: Any, default=0.0):
    try:
        v = float(value)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


_IMG_MD_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_IMG_HTML_RE = re.compile(r"<img\b[^>]*>", re.I)


def _clean_original(text: Any) -> str:
    """清洗原题文本：去掉报告渲染器不支持的图片/HTML，只保留可读文字。"""
    s = _IMG_MD_RE.sub("〔图片/图示〕", str(text or ""))
    s = _IMG_HTML_RE.sub("〔图片/图示〕", s)
    return s.strip()


def _quote_lines(text: Any) -> list[str]:
    """把多行原题文本变成 Markdown 引用块，避免题干里的 Markdown 语法破坏报告结构。"""
    lines = _clean_original(text).splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return [f"> {line.rstrip()}" if line.strip() else ">" for line in lines]


def _nums_text(nums: list, limit: int = 6) -> str:
    """把题号列表排成“第1、2、3题”，过多时截断，避免撑坏表格。"""
    values = [str(n) for n in nums]
    if not values:
        return "—"
    text = "、".join(values[:limit])
    return text + ("…" if len(values) > limit else "")


def _original_block(q: dict) -> list[str]:
    """把一道题的母题题干 / 本题干 / 参考答案 / AI 解析排成 Markdown 引用块。"""
    out: list[str] = []
    raw_stem = str(q.get("stem") or "")
    raw_parent = str(q.get("parent_stem") or "")
    has_image = bool(q.get("needs_image") or _IMG_MD_RE.search(raw_stem) or _IMG_MD_RE.search(raw_parent))
    stem = _clean_original(raw_stem)
    parent_stem = _clean_original(raw_parent)
    answer = _clean_original(q.get("answer") or "")
    solution = _clean_original(q.get("solution") or "")
    reason = " ".join(_clean_original(q.get("difficulty_reason") or "").split())
    method_note = " ".join(_clean_original(q.get("method_note") or "").split())

    if parent_stem and parent_stem != stem:
        out.append("**母题题干（本卷多个小问共用）**")
        out += _quote_lines(parent_stem)
    if stem:
        out.append("**小问题干**" if parent_stem and parent_stem != stem else "**题目原文**")
        out += _quote_lines(stem)
    if has_image:
        out.append("> ⚠️ 本题题干含图片，本文字版报告仅展示已识别的文字部分。")
    if answer:
        out.append("**参考答案**")
        out += _quote_lines(answer)
    if solution:
        out.append("**AI 解析**（AI 生成，仅供参考）")
        out += _quote_lines(solution)
    if method_note:
        out.append(f"**AI 方法说明**（AI 生成，仅供参考）：{method_note}")
    if reason:
        out.append(f"**AI 难度依据**（AI 生成，仅供参考）：{reason}")
    if not (stem or parent_stem):
        out.append("> ⚠️ scope 未识别到本题题干，可在考试详情页「重新上传并识别题目」后重新生成报告。")
    return out



@dataclass
class QuestionRow:
    num: int              # 题号（1..N）
    key: str              # scope_key
    no_label: str         # 原题号（"1.1" 等）
    full_score: float
    difficulty: float | None   # 1~5 星，scope 里的 analysis.difficulty
    tags: list[str]           # 知识点 tags
    method_tags: list[str]    # 解题方法 tags

    # 班级表现
    attempted: int         # 作答人数（缺考不计）
    full_correct: int
    partial: int
    wrong: int
    mean: float
    std_dev: float
    score_rate: float      # (mean / full_score)
    full_rate: float       # (full_correct / attempted)
    correct_rate: float    # ((full+partial)/attempted)
    discrimination: float  # 得分率 × 标准差（仅统计量，不评价好坏）

    # 原题内容（来自 exams.scope_candidates，用于让统计结论可回溯到原题）
    stem: str = ""              # 本题干（小问时为小问题干）
    parent_stem: str = ""       # 母题共用题干（如有机物大题背景）
    answer: str = ""            # 参考答案
    solution: str = ""          # AI 解析（analysis.solution）
    difficulty_reason: str = "" # AI 难度依据
    method_note: str = ""       # AI 方法说明（analysis.method）
    needs_image: bool = False   # 题干是否含图片（文字版无法完整呈现）

    def verdict(self) -> str:
        """纯数据难度定性，**不评价题目好坏**。

        只根据得分率（$p$）和 AI 难度评级（若有）给出：
        - 超易 / 易 / 中等 / 难 / 超难
        绝不出现"好题 / 送分题 / 超难题"这类带评价色彩的标签。
        """
        if self.attempted == 0:
            return "无作答"
        p = self.score_rate
        if p >= 0.85:
            level = "超易"
        elif p >= 0.65:
            level = "易"
        elif p >= 0.45:
            level = "中等"
        elif p >= 0.25:
            level = "难"
        else:
            level = "超难"
        # 若有 AI 难度评级，标注一下，供老师判断"是题真难还是教学没覆盖"
        if self.difficulty is not None:
            if (self.difficulty >= 4 and p >= 0.65) or (self.difficulty <= 2 and p <= 0.45):
                return f"{level}（AI 标 {self.difficulty:.0f} 星，得分率 {p*100:.0f}%）"
        return level


def _cluster_wrong_tags(rows: list, columns: list, key_meta: dict, present_totals: list) -> dict:
    """错题关联聚类（纯统计，不调 AI）。

    三层产出：
      1) 每位实考学生 → 他错题（得分 < 该题满分 × 0.5）对应的 tags + method_tags 合并集合
      2) tag-tag 共现 + Lift：lift = P(t_i ∩ t_j) / (P(t_i)·P(t_j))，衡量"如果一个学生错了 t_i，
         他同时错 t_j 的概率是随机预期的多少倍"
      3) 学生两两 Jaccard → 并查集连通分量 = 错题画像相似的学生群体

    绝不做的事：不推断学生之间有什么关系（同个小组、同个老师补过课…），只给**原始统计关联**。
    """
    # --- Step 1: 每位实考学生的错题 tag set ---
    present_ids: set[int] = set()
    for r in rows:
        if r.get("status") == "absent":
            continue
        # present_totals 是 build_report 里从 rows 的 total 字段来的，
        # 但 rows 原始结构是 score_matrix.rows = [{student_id,display_name,student_no,total,status,per_question_scores}, ...]
        if r.get("total") is None or r.get("total", -1) < 0:
            continue
        present_ids.add(int(r["student_id"]))

    # 每题 full_score + key 的快速查表
    col_by_num: dict[int, dict] = {}
    for col in columns:
        try:
            col_by_num[int(col["num"])] = col
        except (KeyError, ValueError):
            continue

    student_wrong_tags: dict[int, dict] = {}  # student_id → {name, student_no, total, wrong_tags:set}
    for r in rows:
        sid = int(r["student_id"])
        if r.get("status") == "absent":
            continue
        if r.get("total") is None:
            continue
        cells = r.get("cells") or {}  # cells: {"1": {"score": 1.0, "verdict": "对"}, ...}
        wrong_tags: set[str] = set()
        wrong_q_count = 0
        for num_str, cell_info in cells.items():
            try:
                num = int(num_str)
            except ValueError:
                continue
            if not isinstance(cell_info, dict):
                continue
            score_v = cell_info.get("score")
            if score_v is None:
                continue
            try:
                score_v = float(score_v)
            except (TypeError, ValueError):
                continue
            col = col_by_num.get(num)
            if not col:
                continue
            full_q = _num(col.get("full_score"), 0)
            if full_q <= 0:
                continue
            # 得分率 < 50% 算错题（含半对）
            if score_v / full_q < 0.5:
                wrong_q_count += 1
                key = col.get("key") or ""
                meta = key_meta.get(key, {})
                for t in meta.get("tags", []) or []:
                    wrong_tags.add(t)
                for t in meta.get("method_tags", []) or []:
                    wrong_tags.add(t)
        student_wrong_tags[sid] = {
            "name": r.get("display_name", ""),
            "student_no": r.get("student_no", ""),
            "total": r.get("total"),
            "wrong_tags": wrong_tags,
            "wrong_q_count": wrong_q_count,
        }

    n_students = len(student_wrong_tags)
    if n_students < 2:
        return {
            "ok": False, "reason": "实考学生数 < 2，聚类无意义",
            "tag_pairs": [], "clusters": [], "n_students": n_students,
        }
    # 至少要有 tags 才能聚类
    all_tags: set[str] = set()
    for s in student_wrong_tags.values():
        all_tags |= s["wrong_tags"]
    if len(all_tags) < 2:
        return {
            "ok": False, "reason": "错题涉及的知识点 tags < 2，无法做关联",
            "tag_pairs": [], "clusters": [], "n_students": n_students,
        }

    # --- Step 2: tag 频次 + tag-tag 共现 ---
    tag_freq: dict[str, int] = Counter()
    for s in student_wrong_tags.values():
        tag_freq.update(s["wrong_tags"])

    cooccur: dict[tuple[str, str], int] = Counter()
    tag_list = sorted(all_tags)
    for s in student_wrong_tags.values():
        ts = sorted(s["wrong_tags"])
        for i, t1 in enumerate(ts):
            for t2 in ts[i+1:]:
                cooccur[(t1, t2)] += 1

    N = n_students
    lift_pairs: list[dict] = []
    for (t1, t2), cnt in cooccur.items():
        f1, f2 = tag_freq[t1], tag_freq[t2]
        # 期望共现数（完全独立）= N × (f1/N) × (f2/N) = f1·f2/N
        expected = f1 * f2 / N if N > 0 else 1e-9
        lift = cnt / expected if expected > 0 else 0
        lift_pairs.append({
            "t1": t1, "t2": t2, "cooccur": cnt,
            "freq1": f1, "freq2": f2, "lift": lift,
        })
    # 过滤并排序：至少 3 人共同错（sample 太小没意义），lift > 1.5
    lift_pairs = [p for p in lift_pairs if p["cooccur"] >= 3 and p["lift"] >= 1.5]
    lift_pairs.sort(key=lambda x: -x["lift"])

    # --- Step 3: 学生 Jaccard 聚类（并查集） ---
    student_ids = sorted(student_wrong_tags.keys())
    parent: dict[int, int] = {sid: sid for sid in student_ids}

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int):
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[ra] = rb

    # 两两算 Jaccard，≥ 0.6 就连边（半对同学就归一组）
    threshold = 0.6
    for i, a in enumerate(student_ids):
        tags_a = student_wrong_tags[a]["wrong_tags"]
        if not tags_a:
            continue
        for b in student_ids[i+1:]:
            tags_b = student_wrong_tags[b]["wrong_tags"]
            if not tags_b:
                continue
            inter = len(tags_a & tags_b)
            uni = len(tags_a | tags_b)
            if uni == 0:
                continue
            jacc = inter / uni
            if jacc >= threshold:
                _union(a, b)

    # 收集分量
    comps: dict[int, list[int]] = {}
    for sid in student_ids:
        r = _find(sid)
        comps.setdefault(r, []).append(sid)

    clusters: list[dict] = []
    for root, members in comps.items():
        if len(members) < 2:
            continue  # 至少 2 人才算群体
        wrong_sets = [student_wrong_tags[m]["wrong_tags"] for m in members]
        # 共性标签：所有成员都错的 tag（交集），或 ≥ 60% 成员错的 tag
        tag_member_cnt: dict[str, int] = Counter()
        for ws in wrong_sets:
            tag_member_cnt.update(ws)
        common_tags_any = sorted([t for t, c in tag_member_cnt.items() if c >= 2])
        common_tags_majority = sorted([t for t, c in tag_member_cnt.items() if c >= max(2, len(members) * 0.6)])
        clusters.append({
            "size": len(members),
            "members": [{"name": student_wrong_tags[m]["name"],
                         "student_no": student_wrong_tags[m]["student_no"],
                         "total": student_wrong_tags[m]["total"],
                         "wrong_tags_cnt": len(student_wrong_tags[m]["wrong_tags"]),
                         "wrong_q_count": student_wrong_tags[m]["wrong_q_count"]}
                        for m in members],
            "common_tags_any": common_tags_any,
            "common_tags_majority": common_tags_majority,
        })
    clusters.sort(key=lambda c: -c["size"])

    return {
        "ok": True,
        "n_students": n_students,
        "tag_pairs": lift_pairs[:15],
        "clusters": clusters,
        "n_single_students": sum(1 for cs in comps.values() if len(cs) == 1),
        "threshold_jaccard": threshold,
    }


def build_report(
    exam: dict,
    scope_candidates: list,
    score_matrix: dict,
    exam_full_score: float = 100.0,
) -> dict:
    """主入口。输入必须是完整数据，缺啥在返回 dict 的 notes 里说明。"""
    notes: list[str] = []
    if not scope_candidates:
        notes.append("⚠️ 本次考试无题目 scope 数据，无法逐题分析——请先在考试详情页「重新上传并识别题目」后再生成报告。")

    # --- 1. 题目级元数据 ---
    key_meta = {}  # scope_key → meta dict
    difficulty_by_num: dict[int, float | None] = {}
    if scope_candidates:
        for parent in scope_candidates:
            if not isinstance(parent, dict):
                continue
            subs = parent.get("subquestions") or []
            if subs:
                items = subs
            else:
                items = [parent]
            parent_stem = str(parent.get("stem") or "").strip()
            for item in items:
                if not isinstance(item, dict):
                    continue
                key = item.get("key")
                if not key:
                    continue
                analysis = item.get("analysis") if isinstance(item.get("analysis"), dict) else {}
                tags = item.get("tags") or analysis.get("tags", [])
                mts = item.get("method_tags") or analysis.get("method_tags", [])
                difficulty = analysis.get("difficulty") or item.get("difficulty")
                try:
                    difficulty = float(difficulty) if difficulty is not None and 1 <= float(difficulty) <= 5 else None
                except (TypeError, ValueError):
                    difficulty = None
                full_score = item.get("full_score") or analysis.get("full_score") or item.get("max_score") or analysis.get("max_score")
                try:
                    full_score = float(full_score) if full_score is not None else None
                except (TypeError, ValueError):
                    full_score = None
                if not isinstance(tags, list):
                    tags = []
                if not isinstance(mts, list):
                    mts = []
                tags = [str(t).strip() for t in tags if t and str(t).strip()]
                mts = [str(t).strip() for t in mts if t and str(t).strip()]
                key_meta[key] = {
                    "tags": tags,
                    "method_tags": mts,
                    "full_score": full_score,
                    "difficulty": difficulty,
                    # 原题内容：题干 / 答案 / 解析，全部保留，供报告回溯到原题
                    "stem": str(item.get("stem") or "").strip(),
                    "parent_stem": parent_stem if subs else "",
                    "answer": str(item.get("answer") or "").strip(),
                    "solution": str(analysis.get("solution") or item.get("solution") or "").strip(),
                    "difficulty_reason": str(analysis.get("difficulty_reason") or item.get("difficulty_reason") or "").strip(),
                    "method": str(analysis.get("method") or item.get("method") or "").strip(),
                    "needs_image": bool(item.get("needs_image") or item.get("stem_images")
                                        or (parent.get("needs_image") if subs else False)),
                }
    has_difficulty = any(m.get("difficulty") for m in key_meta.values())
    if not has_difficulty:
        notes.append("ℹ️ scope 里没有 AI 难度评级（analysis.difficulty）——可能还没跑「AI 复核」，报告里跳过题目难度分析。")
    if not key_meta:
        notes.append("ℹ️ scope 里没有有效题目元数据（tags / method_tags / full_score 皆空）。")
    content_coverage = {
        "total": len(key_meta),
        "stem": sum(1 for m in key_meta.values() if m.get("stem") or m.get("parent_stem")),
        "answer": sum(1 for m in key_meta.values() if m.get("answer")),
        "solution": sum(1 for m in key_meta.values() if m.get("solution")),
    }
    if content_coverage["total"] and content_coverage["stem"] < content_coverage["total"]:
        notes.append(f"ℹ️ 有 {content_coverage['total'] - content_coverage['stem']} 道题未识别到题干，"
                     f"报告中原题展示会明确标注缺失，不含任何推测内容。")

    # --- 2. 逐题班级表现 ---
    columns = score_matrix.get("columns") or []
    rows = score_matrix.get("rows") or []
    total_summary = score_matrix.get("summary") or {}
    total_mean = _num(total_summary.get("total_mean"))
    total_median = _num(total_summary.get("total_median"))
    total_std = _num(total_summary.get("total_std"))

    per_q: list[QuestionRow] = []
    for col in columns:
        num = int(col["num"])
        key = col.get("key") or ""
        meta = key_meta.get(key, {})
        stats = col.get("class_stats") or {}
        full_q = _num(col.get("full_score"), _num(exam_full_score) / max(len(columns), 1))
        mean_score = _num(stats.get("mean"))
        attempted = int(stats.get("attempted", 0))
        fc = int(stats.get("full_correct", 0))
        partial = int(stats.get("partial", 0))
        wrong = int(stats.get("wrong", 0))
        std_dev = _num(stats.get("std_dev"))
        score_rate = (mean_score / full_q) if full_q > 0 else 0.0
        full_rate = (fc / attempted) if attempted else 0.0
        correct_rate = ((fc + partial) / attempted) if attempted else 0.0
        discrimination = score_rate * std_dev
        difficulty_by_num[num] = meta.get("difficulty")
        per_q.append(QuestionRow(
            num=num, key=key, no_label=str(col.get("no") or num),
            full_score=full_q, difficulty=meta.get("difficulty"),
            tags=meta.get("tags", []), method_tags=meta.get("method_tags", []),
            attempted=attempted, full_correct=fc, partial=partial, wrong=wrong,
            mean=mean_score, std_dev=std_dev,
            score_rate=score_rate, full_rate=full_rate, correct_rate=correct_rate,
            discrimination=discrimination,
            stem=meta.get("stem", ""), parent_stem=meta.get("parent_stem", ""),
            answer=meta.get("answer", ""), solution=meta.get("solution", ""),
            difficulty_reason=meta.get("difficulty_reason", ""),
            method_note=meta.get("method", ""),
            needs_image=bool(meta.get("needs_image")),
        ))

    if not per_q:
        notes.append("ℹ️ 没有逐题分数数据——请老师用小分表（scorecard）批量导入后再生成报告。")

    # --- 3. 知识点/方法聚合 ---
    per_tag: dict[str, dict[str, int | float]] = {}
    per_method: dict[str, dict[str, int | float]] = {}
    for q in per_q:
        for tag in q.tags:
            info = per_tag.setdefault(tag, {
                "covered_q": 0, "wrong": 0, "partial": 0, "full_correct": 0,
                "total_attempted": 0, "total_full_score": 0.0, "sum_score": 0.0,
                "nums": [],
            })
            info["covered_q"] += 1
            info["nums"].append(q.num)
            info["total_attempted"] += q.attempted
            info["total_full_score"] += q.full_score * q.attempted
            info["sum_score"] += q.mean * q.attempted
            info["full_correct"] += q.full_correct
            info["partial"] += q.partial
            info["wrong"] += q.wrong
        for method in q.method_tags:
            info = per_method.setdefault(method, {
                "covered_q": 0, "wrong": 0, "partial": 0, "full_correct": 0,
                "total_attempted": 0, "total_full_score": 0.0, "sum_score": 0.0,
                "nums": [],
            })
            info["covered_q"] += 1
            info["nums"].append(q.num)
            info["total_attempted"] += q.attempted
            info["total_full_score"] += q.full_score * q.attempted
            info["sum_score"] += q.mean * q.attempted
            info["full_correct"] += q.full_correct
            info["partial"] += q.partial
            info["wrong"] += q.wrong
    # 算 rate
    for info in list(per_tag.values()) + list(per_method.values()):
        ta = info["total_attempted"] or 1
        tfs = info["total_full_score"] or 1
        info["mean_score"] = _num(info["sum_score"] / ta)
        info["score_rate"] = _num(info["sum_score"] / tfs)
        info["full_rate"] = _num(info["full_correct"] / ta) if ta else 0.0
        info["wrong_rate"] = _num(info["wrong"] / ta) if ta else 0.0

    weak_tags = sorted(per_tag.items(), key=lambda kv: kv[1]["score_rate"])[:5]
    strong_tags = sorted(per_tag.items(), key=lambda kv: kv[1]["score_rate"], reverse=True)[:5]
    weak_methods = sorted(per_method.items(), key=lambda kv: kv[1]["score_rate"])[:5]
    strong_methods = sorted(per_method.items(), key=lambda kv: kv[1]["score_rate"], reverse=True)[:5]

    # --- 4. 难度 vs 得分率交叉（一道题到底"难不难"） ---
    diff_cross: list[dict] = []
    for q in per_q:
        if q.difficulty is None:
            continue
        diff_cross.append({
            "num": q.num, "difficulty": q.difficulty,
            "score_rate": q.score_rate, "discrimination": q.discrimination,
            "verdict": q.verdict(), "tags": q.tags[:3],
        })

    # --- 5. 分数段（基于总分） ---
    present_totals = [_num(r.get("total"), -1) for r in rows if r.get("total") is not None and r.get("status") != "absent"]
    present_totals = [t for t in present_totals if t >= 0]
    absent_count = sum(1 for r in rows if r.get("status") == "absent")
    score_bands: dict[str, int] = {}
    full = _num(exam_full_score, 100.0)
    if present_totals:
        bands = [
            ("超纲 / 未达半数", 0, full * 0.4),
            ("待努力 40%–60%", full * 0.4, full * 0.6),
            ("合格 60%–80%",    full * 0.6, full * 0.8),
            ("良好 80%–90%",    full * 0.8, full * 0.9),
            ("优秀 90%–100%",   full * 0.9, full + 0.1),
        ]
        for label, lo, hi in bands:
            score_bands[label] = sum(1 for t in present_totals if lo <= t < hi)

    # --- 6. 关键发现（纯 if/else，不 AI 猜） ---
    findings: list[str] = []
    if total_mean > 0 and full > 0:
        rate = total_mean / full
        if rate >= 0.85:
            findings.append(f"✅ 全班均分 {total_mean:.1f} / {full:.0f}（得分率 {rate*100:.1f}%），整体表现优秀")
        elif rate >= 0.7:
            findings.append(f"✅ 全班均分 {total_mean:.1f} / {full:.0f}（得分率 {rate*100:.1f}%），整体合格以上")
        elif rate >= 0.5:
            findings.append(f"⚠️ 全班均分 {total_mean:.1f} / {full:.0f}（得分率 {rate*100:.1f}%），有半数以上学生未达及格线")
        else:
            findings.append(f"⚠️ 全班均分 {total_mean:.1f} / {full:.0f}（得分率 {rate*100:.1f}%），试卷难度或教学覆盖存在明显问题")
    if present_totals and total_std > 0:
        findings.append(f"📊 标准差 {total_std:.1f}，最高 {max(present_totals):.1f}，最低 {min(present_totals):.1f}（差距 {max(present_totals)-min(present_totals):.1f}）")
        if total_std > full * 0.12:
            findings.append(f"🔺 标准差超过满分 12%，学生群体分化明显（区分度好但可能有分层教学空间）")
    if absent_count:
        findings.append(f"ℹ️ 本次考试缺考 {absent_count} 人（占总报名 {(absent_count / (len(rows) or 1))*100:.0f}%）")
    # 题层面
    easy_ones = [q for q in per_q if q.score_rate >= 0.85 and q.attempted >= 5]
    hard_ones = [q for q in per_q if q.score_rate <= 0.35 and q.attempted >= 5]
    if easy_ones:
        nums = "、".join(f"第{q.num}题(得分率{q.score_rate*100:.0f}%)" for q in easy_ones[:5])
        findings.append(f"🟢 以下题目全班答得好，建议后续变式加深：{nums}")
    if hard_ones:
        nums = "、".join(f"第{q.num}题(得分率{q.score_rate*100:.0f}%)" for q in hard_ones[:5])
        findings.append(f"🔴 以下题目全班普遍没答出来，建议知识点回炉或拆分讲解：{nums}")
    # Tag 层面
    if weak_tags:
        tag = weak_tags[0][0]
        info = weak_tags[0][1]
        findings.append(f"📌 全班最弱知识点：「{tag}」（覆盖 {info['covered_q']} 道题，平均得分率 {info['score_rate']*100:.0f}%）")
    if strong_tags:
        tag = strong_tags[0][0]
        info = strong_tags[0][1]
        findings.append(f"🌟 全班最扎实知识点：「{tag}」（覆盖 {info['covered_q']} 道题，平均得分率 {info['score_rate']*100:.0f}%）")

    # --- 7. 错题关联聚类（学生 × 错题知识点 → tag 共现 + 学生群体） ---
    clusters_info = _cluster_wrong_tags(rows, columns, key_meta, present_totals)

    # --- 8. 缺少的数据（告诉老师哪些地方报告没覆盖到） ---
    missing: list[str] = []
    if not has_difficulty:
        missing.append("AI 难度评级——请对试卷跑一次「AI 复核」")
    if not per_tag:
        missing.append("知识点 tags / method_tags——试卷 scope 未填 tag")
    if not per_q:
        missing.append("逐题小分——请用 scorecard 小分表批量导入")
    if key_meta:
        lack_stem = content_coverage["total"] - content_coverage["stem"]
        lack_answer = content_coverage["total"] - content_coverage["answer"]
        lack_solution = content_coverage["total"] - content_coverage["solution"]
        if lack_stem:
            missing.append(f"部分题目题干（缺 {lack_stem} 道）——可在考试详情页「重新上传并识别题目」")
        if lack_answer:
            missing.append(f"部分题目参考答案（缺 {lack_answer} 道）——scope 识别时未提取到答案")
        if lack_solution:
            missing.append(f"部分题目 AI 解析（缺 {lack_solution} 道）——对试卷跑一次「AI 复核」可补齐")

    return {
        "exam_title": exam.get("title") or "",
        "exam_date": exam.get("exam_date") or "",
        "subject": exam.get("subject") or exam.get("course_subject") or "",
        "full_score": float(full),
        "student_count": len(rows),
        "present_count": len(present_totals),
        "absent_count": absent_count,
        "content_coverage": content_coverage,
        "exam_summary": {
            "mean": total_mean, "median": total_median, "std": total_std,
            "max": max(present_totals) if present_totals else 0,
            "min": min(present_totals) if present_totals else 0,
            "score_bands": score_bands,
        },
        "questions": [{
            "num": q.num, "no_label": q.no_label, "key": q.key,
            "full_score": q.full_score, "difficulty": q.difficulty,
            "tags": q.tags, "method_tags": q.method_tags,
            "attempted": q.attempted, "full_correct": q.full_correct,
            "partial": q.partial, "wrong": q.wrong,
            "mean": q.mean, "std_dev": q.std_dev,
            "score_rate": q.score_rate, "full_rate": q.full_rate, "correct_rate": q.correct_rate,
            "discrimination": q.discrimination, "verdict": q.verdict(),
            # 原题内容：供报告逐题展示并让结论可回溯
            "stem": q.stem, "parent_stem": q.parent_stem,
            "answer": q.answer, "solution": q.solution,
            "difficulty_reason": q.difficulty_reason, "method_note": q.method_note,
            "needs_image": q.needs_image,
        } for q in per_q],
        "tags": [{
            "tag": t, "covered_q": info["covered_q"],
            "nums": sorted(set(info["nums"])),
            "mean_score": info["mean_score"], "score_rate": info["score_rate"],
            "full_rate": info["full_rate"], "wrong_rate": info["wrong_rate"],
        } for t, info in sorted(per_tag.items(), key=lambda kv: kv[1]["score_rate"])],
        "methods": [{
            "method": m, "covered_q": info["covered_q"],
            "nums": sorted(set(info["nums"])),
            "mean_score": info["mean_score"], "score_rate": info["score_rate"],
            "full_rate": info["full_rate"], "wrong_rate": info["wrong_rate"],
        } for m, info in sorted(per_method.items(), key=lambda kv: kv[1]["score_rate"])],
        "difficulty_cross": diff_cross,
        "findings": findings,
        "weak_tags": [{"tag": t, **info} for t, info in weak_tags],
        "strong_tags": [{"tag": t, **info} for t, info in strong_tags],
        "weak_methods": [{"method": m, **info} for m, info in weak_methods],
        "clusters": clusters_info,
        "notes": notes,
        "missing": missing,
    }


def render_report_markdown(report: dict) -> str:
    """生成一份**结构完整、公式正确、结论有数字证据**的 Markdown 考试分析报告。

    LaTeX 公式用 ``$...$`` 行内、``$$...$$`` 块级写法，
    配合前端 KaTeX / 后端 render_markdown 渲染。不调 AI 推断。
    """
    L: list[str] = []
    title = report.get("exam_title") or "班级评价报告"
    subject = report.get("subject") or ""
    date = report.get("exam_date") or ""
    full_score = report.get("full_score", 100.0)
    present = report.get("present_count", 0)
    total_stu = report.get("student_count", 0)
    absent = report.get("absent_count", 0)
    es = report.get("exam_summary") or {}
    mean = es.get("mean", 0.0)
    median = es.get("median", 0.0)
    std = es.get("std", 0.0)
    score_rate_total = mean / full_score if full_score > 0 else 0.0

    # --------- 标题页 ---------
    L.append(f"# 📊 {title} — 班级考试分析报告")
    L.append("")
    L.append(f"> **学科**：{subject or '未填写'}  ·  **考试日期**：{date or '—'}  ·  **卷面满分**：{full_score:.0f}")
    L.append(f"> **报名人数**：{total_stu}  ·  **实考**：{present}  ·  **缺考**：{absent}")
    cov = report.get("content_coverage") or {}
    if cov.get("total"):
        L.append(f"> **原题纳入**：题干 {cov.get('stem', 0)}/{cov['total']}  ·  "
                 f"参考答案 {cov.get('answer', 0)}/{cov['total']}  ·  "
                 f"AI 解析 {cov.get('solution', 0)}/{cov['total']}（逐题原文见附录 A）")
    L.append(f"> 生成时间：{datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d %H:%M')}")
    L.append("")

    if report.get("notes"):
        L.append("### ℹ️ 预处理说明")
        for n in report["notes"]:
            L.append(f"- {n}")
        L.append("")

    # ============================================================
    # 一、考试概述与整体评价
    # ============================================================
    L.append("## 一、考试概述与整体评价")
    L.append("")
    # 核心公式展示
    L.append("本次分析涉及以下统计学指标，供参考：")
    L.append("")
    L.append("$$ \\bar{x} = \\frac{1}{n}\\sum_{i=1}^{n} x_i \\qquad \\text{均分} $$")
    L.append("$$ \\sigma = \\sqrt{\\frac{1}{n}\\sum_{i=1}^{n}(x_i - \\bar{x})^2} \\qquad \\text{标准差（数值越大，学生分化越明显）} $$")
    L.append("$$ p = \\frac{\\text{该题全班均分}}{\\text{该题满分}} \\qquad \\text{得分率} $$")
    L.append("$$ D = p \\cdot \\sigma \\qquad \\text{区分度（得分率 × 标准差，越大越能拉开层次）} $$")
    L.append("")

    L.append("### 1.1 核心数字（基于总分）")
    L.append("")
    L.append(f"| 指标 | 数值 | 解读 |")
    L.append(f"|---|---|---|")
    L.append(f"| 均分 $\\bar{{x}}$ | **{mean:.2f}** / {full_score:.0f} | 得分率 ${score_rate_total*100:.1f}\\%$ |")
    L.append(f"| 中位数 | **{median:.2f}** | 一半学生在此之上 |")
    L.append(f"| 标准差 $\\sigma$ | **{std:.2f}** | {'分化明显' if std > full_score*0.12 else '较集中'}")
    mx = es.get("max", 0); mn = es.get("min", 0)
    L.append(f"| 最高分 / 最低分 | {mx:.1f} / {mn:.1f} | 极差 {mx-mn:.1f} |")
    L.append("")

    # 整体定性（纯数据）
    qual_parts = []
    if score_rate_total >= 0.85:
        qual_parts.append(f"全班均分得分率 ${score_rate_total*100:.1f}\\%$，属于**优秀表现**。试卷整体偏易或教学覆盖度非常高")
    elif score_rate_total >= 0.7:
        qual_parts.append(f"全班均分得分率 ${score_rate_total*100:.1f}\\%$，**整体合格以上**，但有分层")
    elif score_rate_total >= 0.5:
        qual_parts.append(f"全班均分得分率 ${score_rate_total*100:.1f}\\%$，**整体未达及格**，需反思试卷难度或教学覆盖")
    else:
        qual_parts.append(f"全班均分得分率仅 ${score_rate_total*100:.1f}\\%$，**大面积失分**，建议重新核算试卷信度与效度")
    if std > full_score * 0.12:
        qual_parts.append(f"标准差 ${std:.1f}$ 超过卷面满分的 12%，学生群体**分化明显**——试卷区分度好，但可能存在分层教学的空间")
    L.append(f"> 💡 **整体解读**：{'；'.join(qual_parts)}。")
    L.append("")

    # 1.2 分数段分布（字符直方图）
    bands = es.get("score_bands") or {}
    if bands and present > 0:
        L.append("### 1.2 分数段分布")
        L.append("")
        L.append("```text")
        max_n = max(bands.values()) if bands else 1
        # 按上限排序
        label_order = ["超纲 / 未达半数", "待努力 40%–60%", "合格 60%–80%", "良好 80%–90%", "优秀 90%–100%"]
        for label in label_order:
            if label not in bands:
                continue
            n = bands[label]
            bar = "█" * int(n / max(1, max_n) * 30)
            pct = n / present * 100
            L.append(f"  {label:22s} │ {bar} {n:3d}人（{pct:5.1f}%）")
        L.append("```")
        L.append("")

    # ============================================================
    # 二、题目整体难度分布（只看难易，不评价题目好坏）
    # ============================================================
    questions = report.get("questions") or []
    if questions:
        L.append("## 二、题目整体难度分布")
        L.append("")
        L.append("难度分档**只按得分率**（$p = \\text{该题均分} / \\text{该题满分}$）划定，不评价题目出得好不好：")
        L.append("")
        L.append("| 难度 | 得分率 $p$ | 含义 |")
        L.append("|---|---|---|")
        L.append("| 🟢 超易 | $p \\ge 85\\%$ | 全班几乎都会 |")
        L.append("| 🔵 易 | $65\\% \\le p < 85\\%$ | 多数学生通过 |")
        L.append("| 🟡 中等 | $45\\% \\le p < 65\\%$ | 约一半学生能过 |")
        L.append("| 🟠 难 | $25\\% \\le p < 45\\%$ | 多数学生答错 |")
        L.append("| 🔴 超难 | $p < 25\\%$ | 少数学生能过 |")
        L.append("")

        bands = {"超易": [], "易": [], "中等": [], "难": [], "超难": []}
        for q in questions:
            p = q["score_rate"]
            if p >= 0.85: bands["超易"].append(q)
            elif p >= 0.65: bands["易"].append(q)
            elif p >= 0.45: bands["中等"].append(q)
            elif p >= 0.25: bands["难"].append(q)
            else: bands["超难"].append(q)

        L.append(f"- 总题数：**{len(questions)}**，其中")
        label_icon = {"超易": "🟢", "易": "🔵", "中等": "🟡", "难": "🟠", "超难": "🔴"}
        for level in ["超易", "易", "中等", "难", "超难"]:
            qs = bands[level]
            if not qs:
                continue
            nums = "、".join(f"第{q['num']}题({q['score_rate']*100:.0f}%)" for q in qs[:6])
            tail = " …" if len(qs) > 6 else ""
            L.append(f"  - {label_icon[level]} **{level}**：{len(qs)} 道 — {nums}{tail}")
        L.append("")

        # 题目难度 vs AI 难度交叉（若有 AI 评级）
        if any(q["difficulty"] is not None for q in questions):
            L.append("### 2.1 题目得分率 vs AI 难度评级交叉")
            L.append("")
            L.append("下表对比" + "**全班实际得分表现**" + "和" + "**AI 对题目的难度估算**" + "，帮助老师区分：")
            L.append("- AI 标易但全班得分率低 → 可能**教学覆盖不到位**")
            L.append("- AI 标难但全班得分率高 → 可能**题目比预期好答**，或 AI 评级偏难")
            L.append("")
            L.append("| 题号 | AI 难度 | 得分率 $p$ | 差值 $p - \\text{预期}$ | 解读 |")
            L.append("|---|---|---|---|---|")
            for q in questions:
                if q["difficulty"] is None:
                    continue
                # AI 难度 1-5 星映射到"预期得分率"：1星=90%, 2星=75%, 3星=60%, 4星=40%, 5星=25%
                expected = {1: 0.90, 2: 0.75, 3: 0.60, 4: 0.40, 5: 0.25}.get(int(q["difficulty"]), 0.60)
                diff_rate = q["score_rate"] - expected
                if diff_rate > 0.15:
                    note = "↑ 得分率远超 AI 预期"
                elif diff_rate < -0.15:
                    note = "↓ 得分率低于 AI 预期"
                else:
                    note = "≈ 基本吻合"
                L.append(f"| 第{q['num']}题 | {q['difficulty']:.0f}★ | ${q['score_rate']*100:.0f}\\%$ | ${diff_rate*100:+.0f}\\%$ | {note} |")
            L.append("")

    # ============================================================
    # 三、知识点掌握情况
    # ============================================================
    tags = report.get("tags") or []
    if tags:
        L.append("## 三、知识点掌握情况")
        L.append("")
        L.append("$$ \\text{知识点得分率} = \\frac{\\text{覆盖该知识点的所有题目的平均得分总和}}{\\text{覆盖该知识点的所有题目的满分总和}} $$")
        L.append("")

        # 分两半展示
        half = max(1, len(tags) // 2)
        L.append("### 3.1 最弱 Top 5")
        L.append("")
        weak = tags[:5]
        L.append("| 排名 | 知识点 | 覆盖题目 | 覆盖题数 | 平均得分 | 得分率 | 全对率 | 错误率 |")
        L.append("|---|---|---|---|---|---|---|---|")
        for i, t in enumerate(weak):
            L.append(f"| {i+1} | **{t['tag']}** | {_nums_text(t.get('nums') or [], 6)} | {t['covered_q']} | {t['mean_score']:.2f} | "
                     f"${t['score_rate']*100:.1f}\\%$ | {t['full_rate']*100:.1f}% | {t['wrong_rate']*100:.1f}% |")
        L.append("")

        L.append("### 3.2 最强 Top 5")
        L.append("")
        strong = tags[-5:]  # 最后 5 个 = 得分率最高（tags 已按得分率升序）
        strong.reverse()
        L.append("| 排名 | 知识点 | 覆盖题目 | 覆盖题数 | 平均得分 | 得分率 |")
        L.append("|---|---|---|---|---|---|")
        for i, t in enumerate(strong):
            L.append(f"| {i+1} | **{t['tag']}** | {_nums_text(t.get('nums') or [], 6)} | {t['covered_q']} | {t['mean_score']:.2f} | ${t['score_rate']*100:.1f}\\%$ |")
        L.append("")

        if weak:
            wt = weak[0]
            L.append(f"> 💡 薄弱知识点「**{wt['tag']}**」覆盖了 {wt['covered_q']} 道题目，但平均得分率只有 ${wt['score_rate']*100:.1f}\\%$，建议单独安排知识点回炉课或小组错题分享。")
        L.append("")

    # ============================================================
    # 四、解题方法掌握情况
    # ============================================================
    methods = report.get("methods") or []
    if methods:
        L.append("## 四、解题方法掌握情况")
        L.append("")
        L.append("| 解题方法 | 覆盖题目 | 覆盖题数 | 平均得分 | 得分率 |")
        L.append("|---|---|---|---|---|")
        for m in methods:
            L.append(f"| **{m['method']}** | {_nums_text(m.get('nums') or [], 6)} | {m['covered_q']} | {m['mean_score']:.2f} | ${m['score_rate']*100:.1f}\\%$ |")
        L.append("")

    # ============================================================
    # 五、逐题详解
    # ============================================================
    if questions:
        L.append("## 五、逐题详解")
        L.append("")
        L.append("| 题号 | 满分 | 难度" + (" (1–5星)" if any(q["difficulty"] is not None for q in questions) else "")
                 + " | 作答 | 全对 | 半对 | 错 | 均值 $\\bar{x}$ | 得分率 $p$ | 区分度 $D$ | 结论 |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|")
        for q in questions:
            diff = f"{q['difficulty']:.1f}" if q["difficulty"] is not None else "—"
            L.append(
                f"| 第{q['num']}题 | {q['full_score']:.1f} | {diff} | {q['attempted']} | "
                f"{q['full_correct']} | {q['partial']} | {q['wrong']} | {q['mean']:.2f} | "
                f"${q['score_rate']*100:.1f}\\%$ | ${q['discrimination']:.2f}$ | {q['verdict']} |")
        L.append("")
        L.append("> 注：**结论列只按得分率分档**（超易/易/中等/难/超难），不评价题目出得好不好。区分度 $D = p \\cdot \\sigma$ 供老师参考题目是否拉开层次。")
        L.append("")

        # 每题详情（纯最难题，去掉"好题"标签）
        key_qs = sorted(questions, key=lambda x: x["score_rate"])[:5]
        for q in key_qs:
            L.append(f"### 🔴 得分率最低：第 {q['num']} 题")
            L.append("")
            L.append(f"- 满分 **{q['full_score']:.1f}**" + (f" ·  AI 难度 {q['difficulty']:.1f} 星" if q["difficulty"] is not None else ""))
            L.append(f"- 班级均值 ${q['mean']:.2f}$，得分率 ${q['score_rate']*100:.1f}\\%$，区分度 $D={q['discrimination']:.2f}$")
            L.append(f"- 作答 {q['attempted']} 人：全对 {q['full_correct']} · 半对 {q['partial']} · 错 {q['wrong']}")
            if q["tags"]:
                L.append(f"- 涉及知识点：{', '.join(q['tags'][:5])}{' …' if len(q['tags']) > 5 else ''}")
            if q["method_tags"]:
                L.append(f"- 解题方法：{', '.join(q['method_tags'][:3])}{' …' if len(q['method_tags']) > 3 else ''}")
            L.append("")
            # 原题原文：让"为什么这题得分率低"可以直接回到题干核对
            L += _original_block(q)
            L.append("")

    # ============================================================
    # 六、错题关联性与学生群体（纯统计聚类，不调 AI）
    # ============================================================
    clusters_info = report.get("clusters") or {}
    if clusters_info.get("ok") and clusters_info.get("tag_pairs"):
        L.append("## 六、错题关联性与学生群体")
        L.append("")
        L.append("本章节从**学生个体**出发，分析错题背后的知识点关联和学生群体画像。")
        L.append("")

        # ---- 6.1 tag-tag 强关联（Lift） ----
        L.append("### 6.1 知识点强关联（Lift 提升度）")
        L.append("")
        L.append("$$ \\text{Lift}(t_1, t_2) = \\frac{P(t_1 \\cap t_2)}{P(t_1) \\cdot P(t_2)} $$")
        L.append("")
        L.append("**Lift** 衡量：随机情况下两位知识点被同一位学生同时错的概率 vs 实际观察到的概率。")
        L.append("- Lift $> 1.5$ 且至少 3 位学生共同错 → 认为**有显著关联**")
        L.append("- Lift $\\approx 1$ → 两件事独立发生，没额外关联")
        L.append("")
        pairs = clusters_info["tag_pairs"]
        tag_nums = {t["tag"]: (t.get("nums") or []) for t in tags}
        L.append("| 知识点 A | 知识点 B | 涉及题目 | 同时错人数 | A 错多少人 | B 错多少人 | Lift |")
        L.append("|---|---|---|---|---|---|---|")
        for p in pairs[:10]:
            involved = _nums_text(sorted(set(tag_nums.get(p["t1"], []) + tag_nums.get(p["t2"], []))), 6)
            L.append(f"| **{p['t1']}** | **{p['t2']}** | {involved} | {p['cooccur']} | {p['freq1']} | {p['freq2']} | ${p['lift']:.1f}\\times$ |")
        L.append("")
        # 挑 1-2 个最突出的给一个"一句话解读"（纯数据，不 AI 猜）
        if pairs:
            top = pairs[0]
            involved = _nums_text(sorted(set(tag_nums.get(top["t1"], []) + tag_nums.get(top["t2"], []))), 6)
            L.append(f"> 💡 最突出的关联：「{top['t1']}」与「{top['t2']}」的 Lift 达到 ${top['lift']:.1f}\\times$，"
                     f"意味着错了「{top['t1']}」的学生里，**{top['cooccur']} 位也同时错了「{top['t2']}」**（涉及 {involved}，"
                     f"原题见附录 A）。"
                     f"这可能是一条教学串联线索——如果两个知识点本身有逻辑依赖关系，建议联合讲解。")
        L.append("")

        # ---- 6.2 学生错题画像聚类 ----
        if clusters_info.get("clusters"):
            L.append("### 6.2 学生错题画像相似群体（Jaccard 聚类）")
            L.append("")
            L.append("把每位实考学生的错题知识点集合两两算 **Jaccard 相似度**：")
            L.append("")
            threshold_jaccard = clusters_info.get("threshold_jaccard", 0.6)
            L.append("$$ J(A, B) = \\frac{|\\text{学生}A\\text{错的知识点} \\cap \\text{学生}B\\text{错的知识点}|} "
                     f"{{|\\text{{学生}}A\\text{{错的知识点}} \\cup \\text{{学生}}B\\text{{错的知识点}}|}} "
                     f"\\ge {threshold_jaccard}$$")
            L.append("")
            L.append(f"达到阈值的学生两两连边，用并查集聚成 **{len(clusters_info['clusters'])} 个群体**，另外有"
                     f" {clusters_info.get('n_single_students', 0)} 位学生独自成一个群体（和任何同学错题画像都不太像）。")
            L.append("")
            for gi, g in enumerate(clusters_info["clusters"], 1):
                L.append(f"#### 群体 #{gi}（{g['size']} 人）")
                L.append("")
                members_sorted = sorted(g["members"], key=lambda m: m.get("total") or 0)
                names = "、".join(f"{m['name']}({m.get('student_no','')})" for m in members_sorted[:8])
                if len(members_sorted) > 8:
                    names += f" … 等 {len(members_sorted)} 人"
                L.append(f"**成员**（按总分从低到高）：{names}")
                L.append("")
                if g.get("common_tags_majority"):
                    L.append(f"**共性错题知识点**（≥ 60% 成员都错）：{', '.join('**'+t+'**' for t in g['common_tags_majority'])}")
                elif g.get("common_tags_any"):
                    L.append(f"**错题知识点集合**（至少 2 人错）：{', '.join(g['common_tags_any'][:10])}")
                L.append("")
        L.append("")

    # ============================================================
    # 附录 A：全部试题原文与参考答案（让报告结论可回溯到原题）
    # ============================================================
    content_qs = [q for q in questions
                  if q.get("stem") or q.get("parent_stem") or q.get("answer") or q.get("solution")]
    if content_qs:
        L.append("## 附录 A：全部试题原文与参考答案")
        L.append("")
        L.append("> 本附录逐题列出系统已识别的题干、参考答案与 AI 解析，报告中的得分率、知识点结论都能回到原题核对。"
                 "未识别到的字段会明确标注缺失，不做任何补写。")
        L.append("")
        seen_parents: set[str] = set()
        for q in content_qs:
            label = f"第 {q['num']} 题"
            if str(q.get("no_label") or "") not in ("", str(q["num"])):
                label += f"（原题号 {q['no_label']}）"
            L.append(f"### {label}")
            L.append("")
            parent_stem = _clean_original(q.get("parent_stem") or "")
            if parent_stem and parent_stem in seen_parents:
                # 同一母题下的多个小问只展示一次共同题干，避免附录重复冗长
                q = {**q, "parent_stem": ""}
            elif parent_stem:
                seen_parents.add(parent_stem)
            L += _original_block(q)
            L.append("")

    # ============================================================
    # 七、本次报告的证据边界（数据不够就明说，绝不猜）
    # ============================================================
    missing = report.get("missing") or []
    L.append("## 七、证据边界声明")
    L.append("")
    L.append("本报告**所有结论均来自系统已落库的原始数据**，未使用 AI 推测。下表列出本次分析的数据局限：")
    L.append("")
    if missing:
        for m in missing:
            L.append(f"- ❌ **未覆盖**：{m}")
    else:
        L.append("- ✅ 数据完整，所有章节均有原始证据支撑。")
    L.append("")
    if cov.get("total"):
        L.append("**已纳入的原始数据**：")
        L.append(f"- ✅ 逐题原题题干（{cov.get('stem', 0)}/{cov['total']} 道）、参考答案（{cov.get('answer', 0)}/{cov['total']} 道）、"
                 f"AI 解析（{cov.get('solution', 0)}/{cov['total']} 道）——均来自 `exams.scope_candidates`，逐题见附录 A")
        L.append("- ✅ AI 给出的难度评级与难度依据（标注为 AI 生成，与本班实际得分率交叉对照）")
        L.append("")
    L.append("**不做的事情（避免臆测）**：")
    L.append("- ❌ 不推断学生答题耗时、思考过程或知识盲区成因（系统没存）")
    L.append("- ❌ 不做本次试卷 vs 历年真题难度/覆盖度对比（没有跨试卷统计接口）")
    L.append("- ❌ 不评试题原创性、改编度或超纲情况（需要课标/历年真题库）")
    L.append("- ❌ 不给出基于具体题目知识点的题目改写建议（不在统计范围内）")
    L.append("")
    L.append("---")
    L.append("*报告由 GradeLogy 班级评价引擎自动生成 · 数据来源：`exams.scope_candidates` + `exam_scores.per_question_scores` + `enrollments`*")
    L.append("")

    return "\n".join(L)
