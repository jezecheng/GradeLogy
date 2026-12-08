"""班级考试评价报告（纯统计版，不调 AI）。

所有推论均来自系统里已落库的原始数据：
  - exams.scope_candidates（每题 tags / method_tags / full_score / analysis.difficulty）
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
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any


def _num(value: Any, default=0.0):
    try:
        v = float(value)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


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
    discrimination: float  # 得分率 × 标准差（越高越"好题"）

    def verdict(self) -> str:
        """纯数据得出的题目定性，不猜。"""
        if self.attempted == 0:
            return "无作答"
        if self.score_rate >= 0.85 and self.full_rate >= 0.7:
            return "送分题（全班几乎都会）"
        if self.score_rate <= 0.25 and self.wrong >= self.attempted * 0.6:
            return "超难题（全班普遍错）"
        if self.std_dev >= 0.6 and self.correct_rate >= 0.3 and self.correct_rate <= 0.75:
            return "好题（区分度明显）"
        if self.difficulty is not None and 4 <= self.difficulty <= 5 and self.score_rate < 0.4:
            return "高难度题（AI 标 4-5 星，得分率低）"
        if self.score_rate >= 0.6 and self.score_rate < 0.85:
            return "常规题（多数通过）"
        return "一般题"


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
                    "stem": str(item.get("stem") or "")[:80],
                }
    has_difficulty = any(m.get("difficulty") for m in key_meta.values())
    if not has_difficulty:
        notes.append("ℹ️ scope 里没有 AI 难度评级（analysis.difficulty）——可能还没跑「AI 复核」，报告里跳过题目难度分析。")
    if not key_meta:
        notes.append("ℹ️ scope 里没有有效题目元数据（tags / method_tags / full_score 皆空）。")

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
            })
            info["covered_q"] += 1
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
            })
            info["covered_q"] += 1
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

    # --- 7. 缺少的数据（告诉老师哪些地方报告没覆盖到） ---
    missing: list[str] = []
    if not has_difficulty:
        missing.append("AI 难度评级——请对试卷跑一次「AI 复核」")
    if not per_tag:
        missing.append("知识点 tags / method_tags——试卷 scope 未填 tag")
    if not per_q:
        missing.append("逐题小分——请用 scorecard 小分表批量导入")

    return {
        "exam_title": exam.get("title") or "",
        "exam_date": exam.get("exam_date") or "",
        "subject": exam.get("subject") or exam.get("course_subject") or "",
        "full_score": float(full),
        "student_count": len(rows),
        "present_count": len(present_totals),
        "absent_count": absent_count,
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
        } for q in per_q],
        "tags": [{
            "tag": t, "covered_q": info["covered_q"],
            "mean_score": info["mean_score"], "score_rate": info["score_rate"],
            "full_rate": info["full_rate"], "wrong_rate": info["wrong_rate"],
        } for t, info in sorted(per_tag.items(), key=lambda kv: kv[1]["score_rate"])],
        "methods": [{
            "method": m, "covered_q": info["covered_q"],
            "mean_score": info["mean_score"], "score_rate": info["score_rate"],
            "full_rate": info["full_rate"], "wrong_rate": info["wrong_rate"],
        } for m, info in sorted(per_method.items(), key=lambda kv: kv[1]["score_rate"])],
        "difficulty_cross": diff_cross,
        "findings": findings,
        "weak_tags": [{"tag": t, **info} for t, info in weak_tags],
        "strong_tags": [{"tag": t, **info} for t, info in strong_tags],
        "weak_methods": [{"method": m, **info} for m, info in weak_methods],
        "notes": notes,
        "missing": missing,
    }


def render_report_markdown(report: dict) -> str:
    """把纯统计 dict 翻译成一份中文 Markdown 报告。

    **不调 AI，直接拼字符串**——这样即使 AI 接口挂了报告也能稳定出。
    AI 润色是可选的"加强版"——调用方自己用 teacher 的默认模型过一遍即可。
    """
    lines: list[str] = []
    title = report.get("exam_title") or "班级评价报告"
    lines.append(f"# 📊 {title} — 班级评价报告")
    meta = []
    if report.get("subject"): meta.append(f"学科：{report['subject']}")
    if report.get("exam_date"): meta.append(f"日期：{report['exam_date']}")
    meta.append(f"满分：{report['full_score']:.0f}")
    meta.append(f"报名：{report['student_count']} 人")
    meta.append(f"实考：{report['present_count']} 人" + (f"（缺考 {report['absent_count']}）" if report.get("absent_count") else ""))
    lines.append("> " + " · ".join(meta))
    lines.append("")

    if report.get("notes"):
        lines.append("## ℹ️ 说明")
        for n in report["notes"]:
            lines.append(f"- {n}")
        lines.append("")

    # 1. 全班概况
    lines.append("## 一、全班概况（基于总分）")
    es = report.get("exam_summary") or {}
    lines.append(f"- 均分 **{es.get('mean', 0):.1f}**  ·  中位数 **{es.get('median', 0):.1f}**  ·  标准差 **{es.get('std', 0):.1f}**")
    lines.append(f"- 最高 **{es.get('max', 0):.1f}**  ·  最低 **{es.get('min', 0):.1f}**  ·  极差 **{es.get('max', 0) - es.get('min', 0):.1f}**")
    bands = es.get("score_bands") or {}
    if bands:
        lines.append("- 分数段分布：")
        for label, n in bands.items():
            if n:
                lines.append(f"  - **{label}**：{n} 人")
    lines.append("")

    # 2. 关键发现（纯 if/else 来的）
    if report.get("findings"):
        lines.append("## 二、关键发现（基于数据，无 AI 推断）")
        for f in report["findings"]:
            lines.append(f"- {f}")
        lines.append("")

    # 3. 知识点榜
    if report.get("tags"):
        lines.append("## 三、知识点表现榜（覆盖题目 × 得分率）")
        lines.append("| 知识点 | 覆盖题数 | 平均得分 | 得分率 | 全对率 | 错误率 |")
        lines.append("|---|---|---|---|---|---|")
        for t in report["tags"]:
            lines.append(
                f"| {t['tag']} | {t['covered_q']} | {t['mean_score']:.2f} | "
                f"{t['score_rate']*100:.1f}% | {t['full_rate']*100:.1f}% | {t['wrong_rate']*100:.1f}% |")
        lines.append("")

    # 4. 方法榜
    if report.get("methods"):
        lines.append("## 四、解题方法表现榜")
        lines.append("| 方法 | 覆盖题数 | 平均得分 | 得分率 |")
        lines.append("|---|---|---|---|")
        for m in report["methods"]:
            lines.append(f"| {m['method']} | {m['covered_q']} | {m['mean_score']:.2f} | {m['score_rate']*100:.1f}% |")
        lines.append("")

    # 5. 逐题
    if report.get("questions"):
        lines.append("## 五、逐题班级表现")
        lines.append("| 题号 | 满分 | 难度 | 作答 | 全对 | 半对 | 错 | 均值 | 得分率 | 区分度 | 结论 |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
        for q in report["questions"]:
            diff = f"{q['difficulty']:.1f}" if q["difficulty"] is not None else "—"
            lines.append(
                f"| 第{q['num']}题 | {q['full_score']:.1f} | {diff} | {q['attempted']} | "
                f"{q['full_correct']} | {q['partial']} | {q['wrong']} | {q['mean']:.2f} | "
                f"{q['score_rate']*100:.1f}% | {q['discrimination']:.2f} | {q['verdict']} |")
        lines.append("")

    # 6. 缺少的数据
    if report.get("missing"):
        lines.append("## ⚠️ 本次报告没覆盖到的地方")
        for m in report["missing"]:
            lines.append(f"- {m}")
        lines.append("")

    return "\n".join(lines)
