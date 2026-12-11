# -*- coding: utf-8 -*-
"""系统题库 AI 生成内容覆盖率检查，输出 HTML Planning 报告。

用法：
  python3 tools/check_system_bank_coverage.py --db /path/to/data.sqlite --out report.html

报告分三层：概览（总量/覆盖率/Top 缺失项）→ 按试卷汇总 → 逐题明细。
"""
import argparse
import datetime as dt
import html
import json
import os
import sqlite3
import sys
import tempfile
from collections import defaultdict
from pathlib import Path


# ---------- 数据提取 ----------
def _text(value):
    return str(value or "").strip()


def extract_part_audit(part, idx):
    """审查单个小问的 AI 生成字段，返回 {has, details, reasons}。"""
    info = {"part_key": part.get("key") or part.get("part_key") or f"p{idx}",
            "ordinal": part.get("ordinal") or idx}
    info["has_stem"] = bool(_text(part.get("stem") or part.get("question")))
    info["has_answer_text"] = bool(_text(part.get("answer") or part.get("answer_text")))
    info["has_solution"] = bool(
        _text(part.get("solution") or part.get("analysis") or part.get("解析")))
    info["has_steps"] = bool(
        _text(part.get("steps") or part.get("solution_steps") or part.get("步骤")))
    info["has_tags"] = bool(part.get("tags") or [])
    info["has_difficulty"] = part.get("difficulty") is not None
    info["has_part_ai_marks"] = bool(part.get("ai_marks") or [])
    # choices / options 是选择题专用，不是必选项
    info["has_choices"] = bool(part.get("choices") or part.get("options") or [])

    missing = []
    if not info["has_answer_text"]:
        missing.append("答案")
    if not info["has_solution"]:
        missing.append("解析")
    if not info["has_steps"]:
        missing.append("解题步骤")
    if not info["has_tags"]:
        missing.append("知识点标签")
    if not info["has_difficulty"]:
        missing.append("难度评级")
    info["missing"] = missing
    info["coverage"] = max(0.0, 1.0 - len(missing) / 5)
    return info


def audit_question(row):
    """审查一道母题（含子问）的所有 AI 字段。"""
    question_json = {}
    try:
        question_json = json.loads(row["question_json"] or "{}")
    except (TypeError, ValueError):
        pass
    if not isinstance(question_json, dict):
        question_json = {}
    ai_marks = []
    try:
        ai_marks = json.loads(row["ai_marks"] or "[]")
    except (TypeError, ValueError):
        pass
    if not isinstance(ai_marks, list):
        ai_marks = []

    # 顶层字段
    top_answer = _text(row["answer"])
    top_difficulty = row["difficulty"]
    top_search_text = _text(row["search_text"])
    top_search_text_len = len(top_search_text)

    # 小问
    parts_raw = (question_json.get("parts")
                 or question_json.get("subquestions")
                 or question_json.get("subs")
                 or [])
    if not isinstance(parts_raw, list):
        parts_raw = []
    parts = [extract_part_audit(part, index) for index, part in enumerate(parts_raw)
             if isinstance(part, dict)]

    # 汇总
    has_any_answer = any(p["has_answer_text"] for p in parts) or bool(top_answer)
    has_any_solution = any(p["has_solution"] for p in parts)
    has_any_steps = any(p["has_steps"] for p in parts)
    has_any_tags = any(p["has_tags"] for p in parts)
    has_any_difficulty = any(p["has_difficulty"] for p in parts) or top_difficulty is not None
    has_any_ai_marks = any(p["has_part_ai_marks"] for p in parts) or bool(ai_marks)

    missing = []
    # 口径：母题层面只要至少有一个小问具备某字段就视为齐全。
    # 小问本身的数据质量由 part.coverage 单独追踪；试卷级统计同时给出小问缺失总数。
    if not has_any_answer:
        missing.append("答案")
    if not has_any_solution:
        missing.append("解析")
    if not has_any_tags:
        missing.append("知识点标签")
    if not has_any_difficulty:
        missing.append("难度评级")
    # 顶层 search_text 是系统生成的，基本应该全量都有；若缺失记为 low-priority
    if top_search_text_len < 10:
        missing.append("检索文本(search_text)")
    if not has_any_steps:
        missing.append("解题步骤")
    if not has_any_ai_marks:
        missing.append("ai_marks")

    total_dim = 7  # 答案/解析/标签/难度/search_text/解题步骤/ai_marks
    return {
        "qid": row["id"],
        "paper_id": row["paper_id"],
        "question_no": row["question_no"],
        "source_key": row["source_key"],
        "parts": parts,
        "part_count": len(parts),
        "missing": missing,
        "coverage": max(0.0, 1.0 - len(missing) / total_dim),
        "ai_marks_count": len(ai_marks),
        "top_answer": bool(top_answer),
        "top_difficulty": top_difficulty is not None,
        "top_search_text_len": top_search_text_len,
    }


def audit(db_path):
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        return {"error": f"数据库文件不存在：{path}"}
    try:
        con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            tables = {row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            required_tables = {"system_bank_papers", "system_bank_questions"}
            missing_tables = sorted(required_tables - tables)
            if missing_tables:
                return {"error": "数据库缺少题库表：" + ", ".join(missing_tables)}

            required_columns = {
                "system_bank_papers": {"id", "title", "subject", "year", "exam_type",
                                        "question_count", "created_at"},
                "system_bank_questions": {"id", "paper_id", "question_no", "source_key",
                                          "question_json", "answer", "difficulty", "ai_marks",
                                          "search_text"},
            }
            for table, expected in required_columns.items():
                actual = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
                missing_columns = sorted(expected - actual)
                if missing_columns:
                    return {"error": f"表 {table} 缺少所需列：{', '.join(missing_columns)}"}

            papers = [dict(row) for row in con.execute(
                "SELECT id,title,subject,year,exam_type,question_count,created_at "
                "FROM system_bank_papers ORDER BY id")]
            paper_meta = {paper["id"]: paper for paper in papers}
            rows = con.execute(
                "SELECT id,paper_id,question_no,source_key,question_json,answer,"
                "difficulty,ai_marks,search_text FROM system_bank_questions ORDER BY id"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return {"error": f"无法读取 SQLite 题库：{exc}"}

    audits = [audit_question(row) for row in rows]
    by_paper = defaultdict(list)
    for item in audits:
        by_paper[item["paper_id"]].append(item)

    paper_summary = []
    for paper_id, items in by_paper.items():
        meta = paper_meta.get(paper_id, {})
        coverage = sum(item["coverage"] for item in items) / len(items)
        all_missing = defaultdict(int)
        for item in items:
            for missing in item["missing"]:
                all_missing[missing] += 1
        paper_summary.append({
            "paper_id": paper_id,
            "title": meta.get("title", f"<unknown #{paper_id}>"),
            "subject": meta.get("subject", ""),
            "year": meta.get("year", ""),
            "exam_type": meta.get("exam_type", ""),
            "created_at": meta.get("created_at", ""),
            "question_count": len(items),
            "coverage": coverage,
            "missing": dict(all_missing),
            "items": items,
        })
    paper_summary.sort(key=lambda paper: (-paper["coverage"], paper["title"]))

    total = len(audits)
    field_totals = defaultdict(int)
    for item in audits:
        for missing in item["missing"]:
            field_totals[missing] += 1
    return {
        "total": total,
        "total_papers": len(paper_summary),
        "field_missing": dict(field_totals),
        "avg_coverage": sum(item["coverage"] for item in audits) / total if total else 0.0,
        "fully_covered": sum(1 for item in audits if not item["missing"]),
        "paper_summary": paper_summary,
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------- HTML 报告 ----------
CSS = """
body { font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
       margin: 24px 32px; color: #222; }
h1 { margin-bottom: 8px; }
h2 { border-bottom: 2px solid #eee; padding-bottom: 4px; margin-top: 40px; }
.summary-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; }
.card { background: #fafafa; border: 1px solid #eee; border-radius: 8px;
        padding: 16px; }
.card .num { font-size: 32px; font-weight: bold; color: #2c6; }
.card .lbl { color: #666; font-size: 13px; }
.bar { height: 8px; background: #eee; border-radius: 4px; margin-top: 8px; }
.bar > div { height: 100%; border-radius: 4px;
             background: linear-gradient(90deg,#e55,#e93); }
table { border-collapse: collapse; width: 100%; font-size: 13px; }
th, td { border-bottom: 1px solid #eee; padding: 6px 10px; text-align: left; }
th { background: #f4f4f4; }
tr:hover { background: #fbfbfb; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 10px;
         font-size: 11px; margin: 1px 2px; background: #fee; color: #a33; }
.badge.ok { background: #efe; color: #3a3; }
.cov-high { color: #2c6; font-weight: bold; }
.cov-mid { color: #d83; font-weight: bold; }
.cov-low { color: #c33; font-weight: bold; }
.paper-block { margin: 24px 0; padding: 16px; background: #fcfcfc;
               border: 1px solid #eee; border-radius: 8px; }
.paper-meta { color: #666; font-size: 12px; margin-bottom: 10px; }
"""
OK_BADGE = '<span class="badge ok">齐全</span>'


def cov_class(v):
    if v >= 0.9:
        return "cov-high"
    if v >= 0.6:
        return "cov-mid"
    return "cov-low"


def render_report(result, db_path):
    if "error" in result:
        return f"<html><body><h1>系统题库覆盖率报告</h1><p>错误：{html.escape(result['error'])}</p></body></html>"

    total = result["total"]
    avg_cov = result["avg_coverage"]
    fully = result["fully_covered"]
    missing_percent = {k: f"{v/total*100:.1f}%" for k, v in result["field_missing"].items()}

    # 概览卡片
    summary_cards = [
        ("题库总量", f"{total:,}", "母题数量"),
        ("覆盖度", f"{avg_cov*100:.1f}%", "平均每道题有多少 AI 字段"),
        ("完全达标", f"{fully}", "所有 7 个维度都齐全的母题"),
        ("试卷数", f"{result['total_papers']}", ""),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="num">{html.escape(str(n))}</div>'
        f'<div class="lbl">{html.escape(lbl)}<br><small>{html.escape(s)}</small></div></div>'
        for lbl, n, s in summary_cards
    )

    # 缺失项统计
    missing_rows = "".join(
        f'<tr><td>{html.escape(k)}</td>'
        f'<td>{v}</td><td>{missing_percent[k]}</td>'
        f'<td><div class="bar"><div style="width:{v/total*100:.1f}%"></div></div></td>'
        f'</tr>'
        for k, v in sorted(result["field_missing"].items(), key=lambda x: -x[1])
    )

    # 试卷列表（按覆盖度低→高）
    paper_rows = []
    for p in sorted(result["paper_summary"], key=lambda x: (x["coverage"], x["title"])):
        missing_badges = "".join(
            f'<span class="badge">{html.escape(k)}: {v}</span>'
            for k, v in sorted(p["missing"].items(), key=lambda x: -x[1])
        )
        paper_rows.append(
            f'<tr><td>{html.escape(str(p["paper_id"]))}</td>'
            f'<td><a href="#paper-{html.escape(str(p["paper_id"]), quote=True)}">'
            f'{html.escape(str(p["title"]))}</a>'
            f'<div class="paper-meta">{html.escape(str(p["subject"] or ""))} · '
            f'{html.escape(str(p["year"] or ""))} · '
            f'{html.escape(str(p["exam_type"] or ""))} · {p["question_count"]}题</div></td>'
            f'<td class="{cov_class(p["coverage"])}">{p["coverage"]*100:.1f}%</td>'
            f'<td>{missing_badges or OK_BADGE}</td></tr>'
        )

    # 试卷详情（只给覆盖度 < 90% 的展开逐题明细，其余只给概览）
    paper_details = []
    for p in sorted(result["paper_summary"], key=lambda x: (x["coverage"], x["title"])):
        items_html = []
        for it in p["items"]:
            badge_str = "".join(
                f'<span class="badge">{html.escape(m)}</span>' for m in it["missing"])
            part_rows = "".join(
                f'<tr><td>·</td><td>{html.escape(str(pt["part_key"]))}</td>'
                f'<td>答案:{pt["has_answer_text"]} 解析:{pt["has_solution"]} '
                f'步骤:{pt["has_steps"]} 标签:{pt["has_tags"]} 难度:{pt["has_difficulty"]}</td></tr>'
                for pt in it["parts"]
            )
            items_html.append(
                f'<tr><td>Q{html.escape(str(it["question_no"] or ""))}</td>'
                f'<td>{html.escape(str(it["source_key"] or ""))}</td>'
                f'<td class="{cov_class(it["coverage"])}">{it["coverage"]*100:.0f}%</td>'
                f'<td>{badge_str or OK_BADGE}</td>'
                f'<td><details><summary>小问明细 ({it["part_count"]})</summary>'
                f'<table><tr><th></th><th>part</th><th>字段</th></tr>{part_rows}</table>'
                f'</details></td></tr>'
            )
        items_table = (
            '<table><tr><th>题号</th><th>source_key</th><th>覆盖度</th>'
            '<th>缺失</th><th>小问</th></tr>' + "".join(items_html) + '</table>'
        )
        paper_details.append(
            f'<div class="paper-block" id="paper-{html.escape(str(p["paper_id"]), quote=True)}">'
            f'<h3>{html.escape(str(p["title"]))} '
            f'<small class="{cov_class(p["coverage"])}">覆盖度 {p["coverage"]*100:.1f}%</small></h3>'
            f'<div class="paper-meta">{html.escape(str(p["subject"] or ""))} · '
            f'{html.escape(str(p["year"] or ""))} · '
            f'{html.escape(str(p["exam_type"] or ""))} · {p["question_count"]}题 · '
            f'created {html.escape(str(p["created_at"] or ""))}</div>'
            f'{items_table}</div>'
        )

    return (
        f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>系统题库 AI 覆盖度报告</title>"
        f"<style>{CSS}</style></head><body>"
        f"<h1>系统题库 AI 生成内容覆盖度报告</h1>"
        f"<p>数据源：<code>{html.escape(db_path)}</code> · 生成时间 {result['generated_at']}</p>"
        f"<h2>概览</h2>"
        f"<div class='summary-grid'>{cards_html}</div>"
        f"<h2>缺失项统计（按维度）</h2>"
        f"<table><tr><th>维度</th><th>缺失题数</th><th>占比</th><th>占比条</th></tr>"
        f"{missing_rows}</table>"
        f"<h2>试卷列表（覆盖度低 → 高）</h2>"
        f"<table><tr><th>ID</th><th>试卷</th><th>覆盖度</th><th>主要缺失</th></tr>"
        f"{''.join(paper_rows)}</table>"
        f"<h2>逐试卷明细</h2>{''.join(paper_details)}"
        f"<hr><p>Planning：对覆盖度 &lt; 90% 的试卷逐题补全缺失字段。</p>"
        f"</body></html>"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="GradeLogy 系统题库 AI 覆盖度检查")
    parser.add_argument("--db", required=True, help="SQLite 题库数据库文件（只读打开）")
    parser.add_argument("--out", default=None,
                        help="HTML 报告文件；默认写到数据库同目录，已存在目标会被原子替换")
    args = parser.parse_args(argv)

    db_path = Path(args.db).expanduser().resolve()
    if not db_path.is_file():
        parser.exit(1, f"错误：DB 不存在或不是普通文件：{db_path}\n")
    out = (Path(args.out).expanduser().resolve() if args.out else
           db_path.parent / f"system-bank-coverage-{dt.date.today().isoformat()}.html")
    if os.path.realpath(out) == os.path.realpath(db_path):
        parser.error("--out 不可指向数据库文件")
    if not out.parent.is_dir():
        parser.error(f"输出目录不存在：{out.parent}")
    if out.exists() and not out.is_file():
        parser.error(f"输出目标不是普通文件：{out}")

    print(f"审计（只读）{db_path} ...")
    result = audit(db_path)
    if "error" in result:
        parser.exit(2, f"错误：{result['error']}\n")
    html_text = render_report(result, str(db_path))
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=f".{out.name}.", suffix=".tmp",
                                         dir=out.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(html_text)
        os.replace(temporary, out)
    except OSError as exc:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
        parser.exit(1, f"报告写入失败：{exc}\n")
    print(f"完成：母题 {result['total']}，试卷 {result['total_papers']}，"
          f"平均覆盖度 {result['avg_coverage']*100:.1f}%，"
          f"完全达标 {result['fully_covered']}")
    for key, value in sorted(result["field_missing"].items(), key=lambda item: -item[1]):
        print(f"  缺 {key}: {value}")
    print(f"HTML 报告 → {out}")
    return 0


if __name__ == "__main__":
    main()
