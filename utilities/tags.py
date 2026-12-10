# -*- coding: utf-8 -*-
"""知识点标签的聚合统计与展示文本。

标签在设置作业范围时由 AI 生成并写入 question_tags；这里把它与逐题批改结果
（questions）按题号关联起来：

- lecture_stats：同一讲、不同学生的横向聚合，找全班共性问题；
- student_stats：同一学生跨作业的纵向聚合，找反复出错的知识点。
"""
import re

_VERDICT_FIELD = {"对": "n_right", "半对": "n_partial", "错": "n_wrong",
                   "无法判定": "n_unknown"}

# The retired scorecard emitter used this reserved source_no format for
# automatically generated manual cards. Keep the rows, but not an active source.
ACTIVE_MANUAL_SOURCE_SQL = "q.source_no NOT GLOB 'exam:[0-9]*:[0-9]*'"

# Alias w denotes a student_weak_points row. Retain raw legacy data, but do
# not treat an exam-only automatic weakness as active learning evidence.
# Explicit personal notes/progress, bank selections and manual questions remain.
ACTIVE_WEAK_SOURCE_SQL = """NOT (
  EXISTS(SELECT 1 FROM exam_tag_results r WHERE r.student_id=w.student_id
             AND r.course_id=w.course_id AND r.tag=w.tag)
  AND COALESCE(w.student_note,'')='' AND w.status='weak'
  AND NOT EXISTS(SELECT 1 FROM question_tags t JOIN lectures l ON l.id=t.lecture_id
                 JOIN submissions s ON s.lecture_id=l.id AND s.student_id=w.student_id
                 WHERE l.course_id=w.course_id AND t.tag=w.tag AND s.report_published=1)
  AND NOT EXISTS(SELECT 1 FROM student_bank_question_reviews r
                 JOIN system_bank_question_tags t ON t.question_id=r.question_id
                 WHERE r.student_id=w.student_id AND t.tag=w.tag)
  AND NOT EXISTS(SELECT 1 FROM student_manual_wrong_questions q
                 JOIN student_manual_question_nodes n ON n.question_id=q.id
                 WHERE q.student_id=w.student_id AND q.course_id=w.course_id
                   AND q.dismissed=0 AND n.node_id=w.node_id
                   AND q.source_no NOT GLOB 'exam:[0-9]*:[0-9]*')
)"""


def _no_key(value):
    """题号自然排序：例2 排在例10 前。"""
    return [int(part) if part.isdigit() else part.casefold()
            for part in re.split(r"(\d+)", str(value or ""))]


def _leading_digits(value):
    m = re.match(r"\s*(?:第\s*)?(\d+)", str(value or ""))
    return m.group(1) if m else ""


def _same_question(tag_no, question_no):
    """标签题号与批改题号是否指同一题：兼容「3.」「第3题」「3(1)」等写法。"""
    a, b = str(tag_no or "").strip(), str(question_no or "").strip()
    if a == b:
        return True
    da, db = _leading_digits(a), _leading_digits(b)
    return bool(da and da == db)


def _tags_by_no(tag_rows):
    out = {}
    for row in tag_rows:
        no = str(row["question_no"] or "").strip()
        tag = str(row["tag"] or "").strip()
        if not no or not tag:
            continue
        bucket = out.setdefault(no, [])
        if tag not in bucket:
            bucket.append(tag)
    return out


def _matched_tags(by_no, question_no):
    exact = by_no.get(str(question_no or "").strip())
    if exact:
        return exact
    merged = []
    for no, tags in by_no.items():
        if _same_question(no, question_no):
            merged += [t for t in tags if t not in merged]
    return merged


def lecture_tags_by_key(db, lecture_id):
    """作业页展示用：{scope key 或题号: [标签]}。"""
    rows = db.execute(
        "SELECT question_key,question_no,tag FROM question_tags "
        "WHERE lecture_id=? ORDER BY id", (lecture_id,)).fetchall()
    out = {}
    for row in rows:
        tag = str(row["tag"] or "").strip()
        if not tag:
            continue
        for key in (row["question_key"], row["question_no"]):
            key = str(key or "").strip()
            if not key:
                continue
            bucket = out.setdefault(key, [])
            if tag not in bucket:
                bucket.append(tag)
    return out


def latest_published_attempts(db, student_id, course_id=None):
    """讲次薄弱点的共同来源：每讲每题取最近已发布判定，标签去重。"""
    sql = ("SELECT s.id AS submission_id,s.lecture_id,l.course_id,l.title AS lecture_title,qt.tag,q.no,q.verdict "
           "FROM submissions s JOIN lectures l ON l.id=s.lecture_id "
           "JOIN question_tags qt ON qt.lecture_id=l.id "
           "JOIN questions q ON q.submission_id=s.id AND q.no=qt.question_no "
           "WHERE s.student_id=? AND s.report_published=1 AND q.verdict<>''")
    params = [student_id]
    if course_id is not None:
        sql += " AND l.course_id=?"
        params.append(course_id)
    latest = {}
    for row in db.execute(sql + " ORDER BY s.id", params):
        item = latest.setdefault((row["lecture_id"], row["no"]), {
            "submission_id": row["submission_id"], "course_id": row["course_id"],
            "lecture_id": row["lecture_id"], "lecture_title": row["lecture_title"],
            "verdict": row["verdict"], "tags": set()})
        item.update(verdict=row["verdict"], lecture_title=row["lecture_title"], submission_id=row["submission_id"])
        item["tags"].add(row["tag"])
    return list(latest.values())


def exam_tag_attempts(db, student_id, course_id=None):
    """Legacy compatibility for cleanup paths: course exams no longer produce verdicts."""
    return []


def verdict_tag_totals(attempts):
    """{tag: [对, 半对, 错, 总数]}，供讲次、考试及显示复用。"""
    totals = {}
    indices = {"对": 0, "半对": 1, "错": 2}
    for attempt in attempts:
        for tag in attempt["tags"]:
            counts = totals.setdefault(tag, [0, 0, 0, 0])
            counts[3] += 1
            if attempt["verdict"] in indices:
                counts[indices[attempt["verdict"]]] += 1
    return totals


def question_difficulty_map(db, lecture_id):
    """Return effective per-question ratings indexed by scope key and question number."""
    rows = db.execute(
        "SELECT question_key,question_no,difficulty,manual_difficulty "
        "FROM question_assessments WHERE lecture_id=?", (lecture_id,)).fetchall()
    by_key, by_no = {}, {}
    for row in rows:
        manual = row["manual_difficulty"]
        ai = row["difficulty"]
        item = {"rating": manual if manual is not None else ai,
                "ai": ai, "manual": manual}
        key = str(row["question_key"] or "").strip()
        no = str(row["question_no"] or "").strip()
        if key:
            by_key[key] = item
        if no:
            by_no[no] = item
    return {"by_key": by_key, "by_no": by_no}


def lecture_stats(db, lecture_id):
    """把本讲标签与全班逐题判定聚合，返回按问题严重程度排序的标签列表。"""
    tag_rows = db.execute(
        "SELECT question_no,tag FROM question_tags "
        "WHERE lecture_id=? AND TRIM(tag)<>''", (lecture_id,)).fetchall()
    if not tag_rows:
        return []
    by_no = _tags_by_no(tag_rows)
    q_rows = db.execute(
        "SELECT q.submission_id,q.no,q.verdict,q.ai_comment FROM questions q "
        "JOIN submissions s ON s.id=q.submission_id "
        "WHERE s.lecture_id=? AND q.verdict<>''", (lecture_id,)).fetchall()

    stats = {}
    for no, tags in by_no.items():
        for tag in tags:
            item = stats.setdefault(tag, {
                "tag": tag, "question_nos": [], "students": set(),
                "n_right": 0, "n_partial": 0, "n_wrong": 0, "n_unknown": 0,
                "sample_comments": []})
            if no not in item["question_nos"]:
                item["question_nos"].append(no)

    counted = set()
    for q in q_rows:
        no = str(q["no"] or "").strip()
        for tag in _matched_tags(by_no, no):
            item = stats[tag]
            item["students"].add(q["submission_id"])
            if no not in item["question_nos"]:
                item["question_nos"].append(no)
            mark = (tag, q["submission_id"], no)
            if mark in counted:
                continue
            counted.add(mark)
            field = _VERDICT_FIELD.get(q["verdict"])
            if field:
                item[field] += 1
            comment = str(q["ai_comment"] or "").strip()
            if (q["verdict"] in ("错", "半对") and comment
                    and comment not in item["sample_comments"]
                    and len(item["sample_comments"]) < 3):
                item["sample_comments"].append(comment)

    out = []
    for item in stats.values():
        item["question_nos"].sort(key=_no_key)
        item["n_students"] = len(item.pop("students"))
        item["n_total"] = (item["n_right"] + item["n_partial"]
                           + item["n_wrong"] + item["n_unknown"])
        out.append(item)
    out.sort(key=lambda x: (-x["n_wrong"], -x["n_partial"],
                            -x["n_students"], x["tag"]))
    return out


def lecture_question_stats(db, lecture_id):
    """按题号聚合全班判定，供横向提示词使用（含标签、错误率、典型评语）。"""
    tag_rows = db.execute(
        "SELECT question_no,tag FROM question_tags "
        "WHERE lecture_id=? AND TRIM(tag)<>''", (lecture_id,)).fetchall()
    by_no = _tags_by_no(tag_rows)
    q_rows = db.execute(
        "SELECT q.no,q.verdict,q.ai_comment FROM questions q "
        "JOIN submissions s ON s.id=q.submission_id "
        "WHERE s.lecture_id=? AND q.verdict<>'' ORDER BY q.id", (lecture_id,)).fetchall()
    stats = {}
    for q in q_rows:
        no = str(q["no"] or "").strip()
        if not no:
            continue
        item = stats.setdefault(no, {
            "no": no, "tags": [], "total": 0, "right": 0,
            "partial": 0, "wrong": 0, "unknown": 0, "comments": []})
        item["total"] += 1
        key = _VERDICT_FIELD.get(q["verdict"], "")
        if key:
            item[key[2:]] += 1      # n_right -> right
        for tag in _matched_tags(by_no, no):
            if tag not in item["tags"]:
                item["tags"].append(tag)
        comment = str(q["ai_comment"] or "").strip()
        if (q["verdict"] in ("错", "半对") and comment
                and comment not in item["comments"] and len(item["comments"]) < 3):
            item["comments"].append(comment)
    out = []
    for item in stats.values():
        item["error_rate"] = round(
            (item["wrong"] + item["partial"]) * 100 / item["total"], 1)
        out.append(item)
    out.sort(key=lambda x: (-x["error_rate"], _no_key(x["no"])))
    difficulty_by_no = question_difficulty_map(db, lecture_id)["by_no"]
    for item in out:
        assessment = difficulty_by_no.get(item["no"])
        item["difficulty"] = assessment["rating"] if assessment else None
    return out


def student_mastery_stats(db, course_id, student_id):
    """按知识点标签聚合该生在本课程各讲的全部判定，用于纵向提示词。"""
    tag_rows = db.execute(
        "SELECT t.lecture_id,t.question_no,t.tag FROM question_tags t "
        "JOIN lectures l ON l.id=t.lecture_id WHERE l.course_id=?",
        (course_id,)).fetchall()
    if not tag_rows:
        return []
    titles = {r["id"]: r["title"] for r in db.execute(
        "SELECT id,title FROM lectures WHERE course_id=?", (course_id,)).fetchall()}
    assessment_rows = db.execute(
        "SELECT a.lecture_id,a.question_no,a.difficulty,a.manual_difficulty "
        "FROM question_assessments a JOIN lectures l ON l.id=a.lecture_id "
        "WHERE l.course_id=?", (course_id,)).fetchall()
    difficulty_by_lecture = {}
    for assessment in assessment_rows:
        rating = (assessment["manual_difficulty"]
                  if assessment["manual_difficulty"] is not None
                  else assessment["difficulty"])
        if rating is not None:
            difficulty_by_lecture.setdefault(assessment["lecture_id"], {})[
                str(assessment["question_no"] or "").strip()] = float(rating)
    by_lecture = {}
    for row in tag_rows:
        by_lecture.setdefault(row["lecture_id"], []).append(row)
    by_lecture = {lid: _tags_by_no(rows) for lid, rows in by_lecture.items()}

    q_rows = db.execute(
        "SELECT l.id AS lecture_id,q.no,q.verdict,q.ai_comment FROM questions q "
        "JOIN submissions s ON s.id=q.submission_id "
        "JOIN lectures l ON l.id=s.lecture_id "
        "WHERE s.student_id=? AND l.course_id=? AND TRIM(q.verdict)<>'' "
        "ORDER BY l.id,q.id", (student_id, course_id)).fetchall()

    stats = {}
    seen_episode = set()
    for q in q_rows:
        lid = q["lecture_id"]
        no = str(q["no"] or "").strip()
        verdict = str(q["verdict"] or "").strip()
        for tag in _matched_tags(by_lecture.get(lid, {}), no):
            item = stats.setdefault(tag, {
                "tag": tag, "n_total": 0, "n_right": 0, "n_partial": 0,
                "n_wrong": 0, "n_unknown": 0, "lecture_ids": set(),
                "lecture_breakdown": {}, "difficulty_sum": 0.0,
                "difficulty_count": 0, "episodes": [], "comments": []})
            item["n_total"] += 1
            field = _VERDICT_FIELD.get(verdict)
            if field:
                item[field] += 1
            item["lecture_ids"].add(lid)
            breakdown_entry = item["lecture_breakdown"].setdefault(lid, {
                "lecture": titles.get(lid, ""), "total": 0,
                "right": 0, "partial": 0, "wrong": 0, "unknown": 0,
                "difficulty_sum": 0.0, "difficulty_count": 0})
            breakdown_entry["total"] += 1
            difficulty = difficulty_by_lecture.get(lid, {}).get(no)
            if difficulty is not None:
                item["difficulty_sum"] += difficulty
                item["difficulty_count"] += 1
                breakdown_entry["difficulty_sum"] += difficulty
                breakdown_entry["difficulty_count"] += 1
            if field:
                breakdown_entry[field[2:]] += 1
            comment = str(q["ai_comment"] or "").strip()
            if verdict in ("错", "半对"):
                mark = (tag, lid, no)
                if mark not in seen_episode and len(item["episodes"]) < 8:
                    seen_episode.add(mark)
                    item["episodes"].append({
                        "lecture": titles.get(lid, ""),
                        "lecture_id": lid,
                        "no": no,
                        "verdict": verdict,
                        "comment": comment,
                    })
                if comment and comment not in item["comments"] and len(item["comments"]) < 3:
                    item["comments"].append(comment)

    out = []
    for item in stats.values():
        lecture_ids = item.pop("lecture_ids")
        item["n_lectures"] = len(lecture_ids)
        breakdown = item.pop("lecture_breakdown")
        item["lecture_results"] = []
        for lecture_id in sorted(lecture_ids, key=lambda lid: (titles.get(lid, "").casefold(), lid)):
            result = breakdown[lecture_id]
            result["error_rate"] = round(
                (result["wrong"] + result["partial"]) * 100 / max(result["total"], 1), 1)
            result["avg_difficulty"] = (
                round(result["difficulty_sum"] / result["difficulty_count"], 2)
                if result["difficulty_count"] else None)
            result.pop("difficulty_sum")
            result.pop("difficulty_count")
            item["lecture_results"].append(result)
        item["avg_difficulty"] = (
            round(item["difficulty_sum"] / item["difficulty_count"], 2)
            if item["difficulty_count"] else None)
        item.pop("difficulty_sum")
        item.pop("difficulty_count")
        item["mastery"] = round(
            (item["n_right"] + item["n_partial"] * 0.5) * 100
            / max(item["n_total"], 1), 1)
        out.append(item)
    out.sort(key=lambda x: (x["mastery"], -x["n_wrong"], x["tag"]))
    return out


def student_stats(db, course_id, student_id):
    """把学生的错/半对记录按知识点标签跨作业聚合，返回薄弱点列表。"""
    rows = [row for row in student_mastery_stats(db, course_id, student_id)
            if row["n_wrong"] or row["n_partial"]]
    rows.sort(key=lambda x: (-x["n_wrong"], -x["n_partial"],
                             -x["n_lectures"], x["tag"]))
    return rows


def student_trend(db, course_id, student_id):
    """按作业给出独立作业表现汇总；各讲不视作时间或难度顺序。"""
    rows = db.execute(
        "SELECT l.id,l.title,COUNT(q.id) AS total,"
        "SUM(CASE WHEN TRIM(q.verdict)='对' THEN 1 ELSE 0 END) AS right_n,"
        "SUM(CASE WHEN TRIM(q.verdict)='半对' THEN 1 ELSE 0 END) AS partial_n,"
        "SUM(CASE WHEN TRIM(q.verdict)='错' THEN 1 ELSE 0 END) AS wrong_n,"
        "SUM(CASE WHEN TRIM(q.verdict)='无法判定' THEN 1 ELSE 0 END) AS unknown_n "
        "FROM questions q JOIN submissions s ON s.id=q.submission_id "
        "JOIN lectures l ON l.id=s.lecture_id "
        "WHERE s.student_id=? AND l.course_id=? AND TRIM(q.verdict)<>'' "
        "GROUP BY l.id ORDER BY l.title COLLATE NOCASE,l.id", (student_id, course_id)).fetchall()
    difficulty_rows = db.execute(
        "SELECT l.id AS lecture_id,COALESCE(a.manual_difficulty,a.difficulty) AS difficulty "
        "FROM question_assessments a JOIN lectures l ON l.id=a.lecture_id "
        "WHERE l.course_id=? AND COALESCE(a.manual_difficulty,a.difficulty) IS NOT NULL "
        "AND EXISTS (SELECT 1 FROM questions q JOIN submissions s ON s.id=q.submission_id "
        "WHERE s.student_id=? AND s.lecture_id=l.id AND q.no=a.question_no "
        "AND TRIM(q.verdict)<>'')", (course_id, student_id)).fetchall()
    difficulty_by_lecture = {}
    for item in difficulty_rows:
        difficulty_by_lecture.setdefault(item["lecture_id"], []).append(float(item["difficulty"]))
    return [{
        "lecture": row["title"], "total": row["total"],
        "right": row["right_n"], "partial": row["partial_n"],
        "wrong": row["wrong_n"], "unknown": row["unknown_n"],
        "correct_rate": round(row["right_n"] * 100 / max(row["total"], 1), 1),
        "avg_difficulty": (round(sum(difficulty_by_lecture.get(row["id"], [])) /
                                   len(difficulty_by_lecture[row["id"]]), 2)
                           if difficulty_by_lecture.get(row["id"]) else None),
        "error_rate": round((row["wrong_n"] + row["partial_n"]) * 100
                             / max(row["total"], 1), 1),
    } for row in rows]


_HABIT_KEYWORDS = (
    ("未作答/空白", ("未作答", "空白", "没写", "未写", "空着")),
    ("计算/粗心", ("计算", "算错", "粗心", "数值")),
    ("单位/有效数字", ("单位", "有效数字", "保留")),
    ("审题/看错", ("审题", "看错", "漏看", "题意")),
    ("格式/书写", ("格式", "书写", "不规范", "符号")),
)


def habit_stats(db, course_id, student_id):
    """从错题评语中做关键词统计，区分知识性失分与作答习惯问题。"""
    rows = db.execute(
        "SELECT q.ai_comment FROM questions q "
        "JOIN submissions s ON s.id=q.submission_id "
        "JOIN lectures l ON l.id=s.lecture_id "
        "WHERE s.student_id=? AND l.course_id=? AND TRIM(q.verdict) IN ('错','半对') "
        "AND TRIM(q.ai_comment)<>''", (student_id, course_id)).fetchall()
    counts = {}
    for row in rows:
        comment = str(row["ai_comment"])
        for name, words in _HABIT_KEYWORDS:
            if any(word in comment for word in words):
                counts[name] = counts.get(name, 0) + 1
    return [{"type": name, "count": count} for name, count in counts.items()]


def latest_analysis(db, kind, lecture_id=0, student_id=0, course_id=0):
    """取最近一次生成的横向/纵向分析，没有返回 None。"""
    if kind == "horizontal":
        return db.execute(
            "SELECT * FROM tag_analyses WHERE kind='horizontal' AND lecture_id=? "
            "ORDER BY id DESC LIMIT 1", (lecture_id,)).fetchone()
    if kind != "vertical" or not course_id:
        raise ValueError("纵向分析必须指定课程")
    return db.execute(
        "SELECT * FROM tag_analyses WHERE kind='vertical' AND student_id=? AND course_id=? "
        "ORDER BY id DESC LIMIT 1", (student_id, course_id)).fetchone()


def render_horizontal_md(result, stats=None):
    """把横向诊断和题目难度证据渲染成 Markdown。"""
    lines = ["## 整体掌握情况",
             str(result.get("overall_summary") or "—").strip(), "",
             "## 高风险知识点"]
    topics = result.get("high_risk_topics") or []
    if not topics:
        lines.append("本次数据还不足以归纳高风险知识点。")
    for topic in topics:
        name = str(topic.get("topic_name") or "未命名知识点").strip()
        rate = str(topic.get("error_rate") or "").strip()
        lines.append(f"- **{name}**" + (f"（错误率 {rate}）" if rate else ""))
        pitfall = str(topic.get("common_pitfall") or "").strip()
        if pitfall:
            lines.append(f"  - 共性失分点：{pitfall}")
        difficulty_note = str(topic.get("difficulty_observation") or "").strip()
        if difficulty_note:
            lines.append(f"  - 难度表现：{difficulty_note}")
    rated = [row for row in (stats or []) if row.get("difficulty") is not None]
    if rated:
        lines += ["", "## 题目难度与全班表现",
                  "| 题号 | 难度 | 对 | 半对 | 错 | 错/半对比例 |",
                  "|---|---:|---:|---:|---:|---:|"]
        for row in rated:
            lines.append(
                f"| {row.get('no') or '—'} | {row['difficulty']:g} 星 "
                f"| {row.get('right', 0)} | {row.get('partial', 0)} "
                f"| {row.get('wrong', 0)} | {row.get('error_rate', 0)}% |")
    suggestions = result.get("teaching_suggestions") or []
    if suggestions:
        lines += ["", "## 讲评课建议"]
        for i, item in enumerate(suggestions, 1):
            lines.append(f"{i}. {str(item).strip()}")
    return "\n".join(lines)


def render_vertical_md(result, stats=None):
    """把纵向诊断结果渲染成 Markdown（stats 参数保留用于兼容旧调用）。"""
    context = stats if isinstance(stats, dict) else {}
    mastery = context.get("module_mastery_stats") or (stats if isinstance(stats, list) else [])
    trend = context.get("trend_data") or []
    profile = str(result.get("learning_profile") or "").strip()
    patterns = [p for p in (result.get("cross_lecture_patterns") or [])
                if isinstance(p, dict)]
    graph_insights = [p for p in (result.get("knowledge_graph_insights") or [])
                      if isinstance(p, dict)]

    lines = ["## 学情画像", profile or "本次分析基于当前课程已批阅且已关联知识点标签的作业记录。"]
    lines += ["", "## 各作业作业概览（独立样本，不代表时间趋势）",
              "| 作业 | 已判定题数 | 平均难度 | 对 | 半对 | 错 | 无法判定 | 错/半对比例 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    if trend:
        for row in trend:
            total = int(row.get("total") or 0)
            error_rate = round((int(row.get("wrong") or 0) + int(row.get("partial") or 0))
                               * 100 / max(total, 1), 1)
            difficulty = (f"{row['avg_difficulty']:g} 星"
                          if row.get("avg_difficulty") is not None else "—")
            lines.append(
                f"| {row.get('lecture') or '未命名作业'} | {total} | {difficulty} "
                f"| {row.get('right', 0)} "
                f"| {row.get('partial', 0)} | {row.get('wrong', 0)} | {row.get('unknown', 0)} "
                f"| {error_rate}% |")
    else:
        lines.append("| 暂无已批阅作业数据 | — | — | — | — | — | — | — |")

    lines += ["", "## 值得深挖的跨作业学习特征"]
    if patterns:
        for item in patterns[:6]:
            title = str(item.get("pattern") or item.get("name") or "学习特征").strip()
            evidence = str(item.get("evidence") or "").strip()
            interpretation = str(item.get("interpretation") or "").strip()
            question = str(item.get("follow_up") or "").strip()
            lines.append(f"### {title}")
            if evidence:
                lines.append(f"- **数据表现：** {evidence}")
            if interpretation:
                lines.append(f"- **可能反映：** {interpretation}")
            if question:
                lines.append(f"- **建议核查：** {question}")
    else:
        lines.append("本次数据暂未支持明确的跨作业学习特征判断；建议结合后续作业继续观察。")

    lines += ["", "## 知识点掌握与重复失分", "| 知识点 | 掌握度* | 平均难度 | 错 | 半对 | 涉及作业 | 作业证据 |",
              "|---|---:|---:|---:|---:|---:|---|"]
    weak_rows = [row for row in mastery if row.get("n_wrong") or row.get("n_partial")]
    weak_rows = sorted(weak_rows, key=lambda row: (-int(row.get("n_wrong") or 0),
                                                    -int(row.get("n_partial") or 0),
                                                    str(row.get("tag") or "")))
    if weak_rows:
        for row in weak_rows[:12]:
            evidence = row.get("lecture_results") or []
            lecture_evidence = []
            for item in evidence:
                if not (item.get("wrong") or item.get("partial")):
                    continue
                difficulty = (f"{item['avg_difficulty']:g}星"
                              if item.get("avg_difficulty") is not None else "难度未评估")
                lecture_evidence.append(
                    f"{item.get('lecture') or '作业'}：{difficulty}，"
                    f"错{item.get('wrong', 0)}/半对{item.get('partial', 0)}")
            evidence_text = "；".join(lecture_evidence)
            avg_difficulty = (f"{row['avg_difficulty']:g} 星"
                              if row.get("avg_difficulty") is not None else "—")
            lines.append(
                f"| {row.get('tag') or '未命名'} | {row.get('mastery', 0)}% | {avg_difficulty} "
                f"| {row.get('n_wrong', 0)} | {row.get('n_partial', 0)} "
                f"| {row.get('n_lectures', 0)} | {evidence_text or '—'} |")
    else:
        lines.append("| 暂未发现明确薄弱知识点 | — | — | 0 | 0 | 0 | — |")
    lines.append("\n*掌握度按正确题数 + 半对题数的 0.5 权重计算；无法判定题计入题数，不计入掌握得分。")

    lines += ["", "## 知识图谱关联与根因诊断"]
    if graph_insights:
        for item in graph_insights[:8]:
            relation = str(item.get("relation") or "关联").strip()
            evidence = str(item.get("evidence") or "").strip()
            interpretation = str(item.get("interpretation") or "").strip()
            lines.append(f"- **{relation}：** {evidence or '图谱与作业数据存在关联。'}"
                         + (f" {interpretation}" if interpretation else ""))
    root_cause = result.get("root_cause_diagnosis") or []
    if root_cause:
        for item in root_cause[:8]:
            chain = str(item.get("weakness_chain") or "知识点诊断").strip()
            analysis = str(item.get("analysis") or "").strip()
            evidence = str(item.get("evidence") or "").strip()
            lines.append(f"- **{chain}**" + (f"：{analysis}" if analysis else ""))
            if evidence:
                lines.append(f"  - 作业证据：{evidence}")
    elif not graph_insights:
        lines.append("暂未发现明确的知识断层；当前图谱/作业数据未形成可核验的前置关系，暂不作因果推断。")

    highlights = result.get("progress_highlights") or []
    lines += ["", "## 稳定优势与掌握较好的知识点"]
    lines += [f"- {str(item).strip()}" for item in highlights] or ["- 暂未发现明显进步点。"]

    habits = result.get("habit_alerts") or []
    if habits:
        lines += ["", "## 作答习惯与非知识性失分"]
        lines += [f"- {str(item).strip()}" for item in habits]
    elif context.get("error_habit_stats"):
        lines += ["", "## 作答习惯与非知识性失分"]
        lines += [f"- {item.get('type')}: {item.get('count')} 次（来自批改评语关键词统计）"
                  for item in context["error_habit_stats"]]
    else:
        lines += ["", "## 作答习惯与非知识性失分", "- 当前评语中暂无稳定重复的习惯性失分证据。"]

    plan = result.get("action_plan") or []
    if plan:
        lines += ["", "## 下一步行动建议"]
        for i, item in enumerate(plan, 1):
            lines.append(f"{i}. {str(item).strip()}")
    else:
        lines += ["", "## 下一步行动建议", "- 暂无足够证据生成个性化计划；建议补充后续作业数据后重新分析。"]
    return "\n".join(lines)


# ---------- 手动编辑标签 ----------
# AI 生成的标签可能不准确；老师可以按题整体替换标签集合，
# 手动写入的行 source='manual'，AI 重新标注时不会被清掉。

MAX_TAG_CHARS = 20
MAX_MANUAL_TAGS = 8
_TAG_SPLIT_RE = re.compile(r"[,，、;；\n]+")


def normalize_tag(raw):
    """去掉首尾空白与常见分隔符，压缩中间空白。"""
    return re.sub(r"\s+", " ", str(raw or "").strip().strip("#、,，;；"))


def split_tags(raw):
    """把逗号/顿号/分号分隔的输入拆成标签列表（保序、去空）。"""
    return [t for t in (normalize_tag(x) for x in _TAG_SPLIT_RE.split(str(raw or ""))) if t]


def replace_question_tags(db, lecture_id, question_key, question_no, raw_tags):
    """整体替换某道题的标签集合，返回 (saved_tags, error)。

    老师手动编辑时以整组提交，避免多次增删产生半途状态；
    同一题重复标签自动去重，超过上限或单标签过长直接拒绝。
    """
    tags = []
    for tag in split_tags(raw_tags):
        if len(tag) > MAX_TAG_CHARS:
            return [], f"标签「{tag[:MAX_TAG_CHARS]}…」超过 {MAX_TAG_CHARS} 字"
        if tag not in tags:
            tags.append(tag)
    if len(tags) > MAX_MANUAL_TAGS:
        return [], f"单题最多 {MAX_MANUAL_TAGS} 个标签"
    key = str(question_key or "").strip()
    no = str(question_no or "").strip()
    if not key and not no:
        return [], "缺少题目标识"
    if key:
        db.execute("DELETE FROM question_tags WHERE lecture_id=?"
                   " AND (question_key=? OR question_no=?)",
                   (lecture_id, key, no))
    else:
        db.execute("DELETE FROM question_tags WHERE lecture_id=? AND question_no=?",
                   (lecture_id, no))
    db.executemany(
        "INSERT INTO question_tags(lecture_id,question_key,question_no,tag,source)"
        " VALUES(?,?,?,?,'manual')",
        [(lecture_id, "", no, tag) for tag in tags])
    return tags, ""


# ---------------------------------------------------------------------------
# 统一 tag 同步链路 v2 — 主表 tags + 中间表 question_tags 双表机制
# ---------------------------------------------------------------------------
#
# tags（主表）：所有唯一标签文本 + ref_count（被多少个题目标过）
#   id INTEGER PRIMARY KEY
#   tag TEXT UNIQUE            -- "时态"
#   category TEXT              -- skills/pos/grammar/usage/method
#   ref_count INTEGER          -- 当前被多少行 question_tags / system_bank_question_tags 引用
#   graph_node_id INTEGER      -- 未来知识图谱关联节点（预留）
#
# question_tags（中间表）：exam/lecture → tag 的多对多映射
#   id, exam_id, lecture_id, question_key, question_no, tag_id (FK→tags.id), tag, source
#
# system_bank_question_tags（题库中间表）：question_id → tag
#   question_id, part_key, tag_id (FK→tags.id), tag, category
#
# 规则：
#   - 同步前先 "upsert tags 主表 + ref_count++"
#   - 同步前先 "DELETE 中间表旧行 + ref_count--"（平衡引用计数）
#   - 删除题目/卷子时：DELETE 中间表行 + ref_count--，**永不物理删 tags 主表**
#     （ref_count=0 保留行 → 方便未来统计"曾经用过但现在没题"的孤立 tag）
#


def get_or_create_tag(db, tag_text, category=""):
    """UPSERT tags 主表，返回 tag_id。ref_count 由调用方管理。
    
    Returns: (tag_id, was_created)
    """
    t = str(tag_text or "").strip()
    if not t:
        return 0, False
    db.execute(
        "INSERT OR IGNORE INTO tags(tag, category) VALUES(?,?)",
        (t, category))
    if category:
        db.execute("UPDATE tags SET category=? WHERE tag=? AND COALESCE(category,'')=''",
                   (category, t))
    row = db.execute(
        "SELECT id FROM tags WHERE tag=?", (t,)).fetchone()
    return (row[0], True) if row else (0, False)


def _increment_refcount(db, tag_ids):
    """给 tags 主表的 ref_count +1。"""
    if not tag_ids:
        return
    db.executemany(
        "UPDATE tags SET ref_count=ref_count+?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
        [(1, tid) for tid in tag_ids if tid])


def _decrement_refcount(db, tag_ids):
    """给 tags 主表的 ref_count -1（不低于 0）。"""
    if not tag_ids:
        return
    db.executemany(
        "UPDATE tags SET ref_count=MAX(0, ref_count-?), updated_at=CURRENT_TIMESTAMP WHERE id=?",
        [(1, tid) for tid in tag_ids if tid])


def _resolve_tag_ids(db, tag_texts):
    """把一组 tag 文本批量 UPSERT 到 tags 主表，返回 {text: id} 映射。"""
    mapping = {}
    for t in tag_texts:
        tid, _ = get_or_create_tag(db, t)
        if tid:
            mapping[t] = tid
    return mapping


def _extract_tag_list(tag_field):
    """从 AI/题库的 tag 字段里抽出纯文本 tag 列表。"""
    out = []
    for item in (tag_field or []):
        if isinstance(item, dict):
            t = str(item.get("tag") or item.get("text") or "").strip()
        else:
            t = str(item or "").strip()
        if t:
            out.append(t)
    return out


def register_published_tag_aliases(db, nodes, subject=""):
    """Persist only teacher-published semantic aliases; draft matches are transient."""
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        for item in node.get("tag_resolution") or []:
            if not isinstance(item, dict) or item.get("status") != "matched":
                continue
            alias = str(item.get("raw") or "").strip()
            canonical = str(item.get("label") or "").strip()
            if not alias or not canonical or alias == canonical:
                continue
            row = db.execute("SELECT id FROM tags WHERE tag=?", (canonical,)).fetchone()
            if row:
                db.execute("INSERT OR IGNORE INTO tag_aliases(alias,tag_id,category,subject) VALUES(?,?,?,?)",
                           (alias, row["id"], item.get("category") or "knowledge", subject or ""))
        register_published_tag_aliases(db, node.get("subquestions") or [], subject)


def walk_questions_extract_tags(nodes):
    """递归遍历 scope_candidates，抽出所有子题的 tag 数据。
    
    Returns: [(parent_key, key, no, tags_list, method_tags_list), ...]
    """
    results = []
    
    def walk(items, parent_key=""):
        for node in (items or []):
            if not isinstance(node, dict):
                continue
            key = str(node.get("key") or node.get("no") or "")
            no = str(node.get("no") or node.get("key") or "")
            tags = _extract_tag_list(node.get("tags"))
            method_tags = _extract_tag_list(node.get("method_tags"))
            if tags or method_tags:
                results.append((parent_key, key or no, no or key, tags, method_tags))
            for sub in (node.get("subquestions") or node.get("children") or []):
                walk([sub] if isinstance(sub, dict) else sub, parent_key=key or parent_key)
    
    walk(nodes)
    return results


# --- 单题同步（手动编辑 / 单道子题 analyze 完） ---

def sync_single_question_tags(db, *, exam_id=0, lecture_id=0,
                              question_key="", question_no="",
                              tags=None, method_tags=None, source_label="ai"):
    """Replace one published question's tag edges, then reconcile derived indexes."""
    assignments = list(dict.fromkeys(
        [(text, "knowledge") for text in _extract_tag_list(tags)] +
        [(text, "method") for text in _extract_tag_list(method_tags)]))
    all_tags = [text for text, _category in assignments]
    if exam_id:
        db.execute(
            "DELETE FROM question_tags WHERE exam_id=? AND question_key=? AND question_no=?",
            (exam_id, question_key, question_no))
    elif lecture_id:
        db.execute(
            "DELETE FROM question_tags WHERE lecture_id=? AND question_key=? AND question_no=?",
            (lecture_id, question_key, question_no))
    tag_id_map = {text: get_or_create_tag(db, text, category)[0]
                  for text, category in assignments}
    if exam_id and assignments:
        db.executemany(
            "INSERT INTO question_tags(lecture_id,exam_id,question_key,question_no,tag_id,tag,source,category)"
            " VALUES(0,?,?,?,?,?,?,?)",
            [(exam_id, question_key, question_no, tag_id_map.get(t, 0), t, source_label, category)
             for t, category in assignments])
    elif lecture_id and assignments:
        db.executemany(
            "INSERT INTO question_tags(lecture_id,exam_id,question_key,question_no,tag_id,tag,source,category)"
            " VALUES(?,0,?,?,?,?,?,?)",
            [(lecture_id, question_key, question_no, tag_id_map.get(t, 0), t, source_label, category)
             for t, category in assignments])
    reconcile_published_tag_refs(db)
    rebuild_tag_cooccurrence(db)


# --- 批量同步（整张卷子 analyze 完 / system_bank 导入完） ---

def sync_scope_candidates(db, *, scope_candidates, exam_id=0, lecture_id=0,
                          source_label="ai", subject=""):
    """把 scope_candidates 里所有子题批量同步。
    
    策略：
    1. 整批取旧 tag_ids → 批量 ref_count--
    2. 全量 UPSERT 新 tag 到主表 → 批量 ref_count++
    3. 批量写中间表（带 tag_id）
    4. 批量更新 tag_cooccurrence
    """
    # Remove this source's prior edges before rebuilding it; retries are idempotent.
    if exam_id:
        db.execute("DELETE FROM question_tags WHERE exam_id=?", (exam_id,))
    elif lecture_id:
        db.execute("DELETE FROM question_tags WHERE lecture_id=?", (lecture_id,))
    
    # 2. 抽取所有 tag + UPSERT 主表
    extracted = walk_questions_extract_tags(scope_candidates)
    all_tag_texts = set()
    for _, _, _, tags, methods in extracted:
        all_tag_texts.update(tags + methods)
    assignments = []
    for _parent_key, _key, _no, knowledge, methods in extracted:
        assignments.extend((text, "knowledge") for text in knowledge)
        assignments.extend((text, "method") for text in methods)
    tag_id_map = {text: get_or_create_tag(db, text, category)[0]
                  for text, category in dict.fromkeys(assignments)}
    
    # 3. 批量写中间表
    co_pairs = []
    for parent_key, key, no, tags, methods in extracted:
        question_assignments = list(dict.fromkeys(
            [(text, "knowledge") for text in tags] + [(text, "method") for text in methods]))
        all_t = [text for text, _category in question_assignments]
        if not question_assignments:
            continue
        if exam_id:
            db.executemany("INSERT INTO question_tags(lecture_id,exam_id,question_key,question_no,tag_id,tag,source,category) "
                           "VALUES(0,?,?,?,?,?,?,?)",
                           [(exam_id, key, no, tag_id_map.get(t, 0), t, source_label, category)
                            for t, category in question_assignments])
        elif lecture_id:
            db.executemany("INSERT INTO question_tags(lecture_id,exam_id,question_key,question_no,tag_id,tag,source,category) "
                           "VALUES(?,0,?,?,?,?,?,?)",
                           [(lecture_id, key, no, tag_id_map.get(t, 0), t, source_label, category)
                            for t, category in question_assignments])
        
        # 共现对
        sorted_tags = sorted(set(all_t))
        for i in range(len(sorted_tags)):
            for j in range(i + 1, len(sorted_tags)):
                co_pairs.append((sorted_tags[i], sorted_tags[j]))

    register_published_tag_aliases(db, scope_candidates, subject)
    
    # Recompute all derived counters from durable published relationships.
    reconcile_published_tag_refs(db)
    rebuild_tag_cooccurrence(db)


# --- 删除链路：删 exam / lecture 时调这里，ref_count-- 但永不删 tags 主表 ---

def delete_source_tags(db, *, exam_id=0, lecture_id=0):
    """删除某个来源的所有中间表行 + ref_count--。tags 主表行永远保留。"""
    old_tag_ids = []
    if exam_id:
        rows = db.execute("SELECT tag_id FROM question_tags WHERE exam_id=?", (exam_id,)).fetchall()
        old_tag_ids = [r["tag_id"] for r in rows if r["tag_id"]]
        db.execute("DELETE FROM question_tags WHERE exam_id=?", (exam_id,))
    elif lecture_id:
        rows = db.execute("SELECT tag_id FROM question_tags WHERE lecture_id=?", (lecture_id,)).fetchall()
        old_tag_ids = [r["tag_id"] for r in rows if r["tag_id"]]
        db.execute("DELETE FROM question_tags WHERE lecture_id=?", (lecture_id,))
    _decrement_refcount(db, old_tag_ids)
    reconcile_published_tag_refs(db)
    rebuild_tag_cooccurrence(db)


# --- 旧版兼容（保留函数名，内部走 v2 主表机制） ---

def sync_question_tags(db, *, source, lecture_id=0, exam_id=0,
                      question_key="", question_no="",
                      tags=None, method_tags=None, source_label="ai"):
    """旧 API 兼容层。"""
    return sync_single_question_tags(
        db, exam_id=exam_id, lecture_id=lecture_id,
        question_key=question_key, question_no=question_no,
        tags=tags, method_tags=method_tags, source_label=source_label)


# --- 内部工具 ---

def _update_cooccurrence(db, tags):
    sorted_tags = sorted(set(tags))
    if len(sorted_tags) < 2:
        _recompute_tag_frequencies(db)
        return
    pairs = [(sorted_tags[i], sorted_tags[j])
             for i in range(len(sorted_tags))
             for j in range(i + 1, len(sorted_tags))]
    db.executemany(
        "INSERT INTO tag_cooccurrence(tag_a,tag_b,co_count,source_count,updated_at)"
        " VALUES(?,?,1,1,CURRENT_TIMESTAMP)"
        " ON CONFLICT(tag_a,tag_b) DO UPDATE SET"
        " co_count=co_count+excluded.co_count,"
        " source_count=source_count+excluded.source_count,"
        " updated_at=CURRENT_TIMESTAMP",
        pairs)
    _recompute_tag_frequencies(db)


def _recompute_tag_frequencies(db):
    db.execute("""UPDATE tag_cooccurrence SET
                  tag_a_freq = (SELECT COUNT(DISTINCT tag_a) FROM tag_cooccurrence c
                                WHERE c.tag_a = tag_cooccurrence.tag_a),
                  tag_b_freq = (SELECT COUNT(DISTINCT tag_b) FROM tag_cooccurrence c
                                WHERE c.tag_b = tag_cooccurrence.tag_b),
                  updated_at = CURRENT_TIMESTAMP""")


def reconcile_published_tag_refs(db):
    """Set counts from published junctions; drafts in hidden workbench courses do not count."""
    counts = {}
    rows = db.execute("""
        SELECT qt.tag_id,qt.lecture_id,qt.exam_id,qt.question_key,qt.question_no,qt.category,
               COALESCE(c.workspace_owner_id,0) AS workspace_owner_id
        FROM question_tags qt
        LEFT JOIN exams e ON e.id=qt.exam_id AND qt.exam_id<>0
        LEFT JOIN courses c ON c.id=e.course_id
        WHERE qt.tag_id>0
    """).fetchall()
    seen = set()
    for row in rows:
        if row["exam_id"] and row["workspace_owner_id"]:
            continue
        key = (row["tag_id"], row["lecture_id"], row["exam_id"], row["question_key"],
               row["question_no"], row["category"] or "")
        if key not in seen:
            seen.add(key)
            counts[row["tag_id"]] = counts.get(row["tag_id"], 0) + 1
    for row in db.execute("SELECT t.tag_id,t.question_id,t.part_key,t.category "
                          "FROM system_bank_question_tags t JOIN system_bank_questions q ON q.id=t.question_id "
                          "JOIN system_bank_papers p ON p.id=q.paper_id "
                          "WHERE t.tag_id>0 AND p.workflow_status='ready'"):
        key = (row["tag_id"], "bank", row["question_id"], row["part_key"], row["category"] or "")
        if key not in seen:
            seen.add(key)
            counts[row["tag_id"]] = counts.get(row["tag_id"], 0) + 1
    db.executemany("UPDATE tags SET ref_count=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                   [(count, tag_id) for tag_id, count in counts.items()])
    db.execute("UPDATE tags SET ref_count=0,updated_at=CURRENT_TIMESTAMP WHERE id NOT IN "
               "(SELECT DISTINCT tag_id FROM question_tags WHERE tag_id>0) "
               "AND id NOT IN (SELECT DISTINCT tag_id FROM system_bank_question_tags WHERE tag_id>0)")


def rebuild_tag_cooccurrence(db):
    """Rebuild co-occurrence from the active lecture/course/bank indexes (idempotent)."""
    from collections import defaultdict

    groups = defaultdict(set)
    rows = db.execute("""
        SELECT qt.lecture_id,qt.exam_id,qt.question_key,qt.question_no,qt.tag
        FROM question_tags qt
        LEFT JOIN exams e ON e.id=qt.exam_id AND qt.exam_id<>0
        LEFT JOIN courses c ON c.id=e.course_id
        WHERE COALESCE(qt.tag,'')<>'' AND NOT (qt.exam_id<>0 AND COALESCE(c.workspace_owner_id,0)>0)
    """).fetchall()
    for row in rows:
        key = ("course", row["lecture_id"], row["exam_id"], row["question_key"], row["question_no"])
        groups[key].add(row["tag"])
    rows = db.execute("SELECT t.question_id,t.part_key,t.tag FROM system_bank_question_tags t "
                       "JOIN system_bank_questions q ON q.id=t.question_id "
                       "JOIN system_bank_papers p ON p.id=q.paper_id "
                       "WHERE COALESCE(t.tag,'')<>'' AND p.workflow_status='ready'").fetchall()
    for row in rows:
        groups[("bank", row["question_id"], row["part_key"])].add(row["tag"])
    pairs = defaultdict(int)
    frequencies = defaultdict(int)
    for labels in groups.values():
        ordered = sorted(labels)
        for tag in ordered:
            frequencies[tag] += 1
        for index, first in enumerate(ordered):
            for second in ordered[index + 1:]:
                pairs[(first, second)] += 1
    db.execute("DELETE FROM tag_cooccurrence")
    db.executemany("INSERT INTO tag_cooccurrence(tag_a,tag_b,co_count,tag_a_freq,tag_b_freq,source_count) "
                   "VALUES(?,?,?,?,?,?)",
                   [(a, b, count, frequencies[a], frequencies[b], count)
                    for (a, b), count in pairs.items()])


# ---- 查询 API ----

def tag_lift(db, tag_a, tag_b):
    """计算两个标签之间的 Lift 值。
    
    Lift(A,B) = P(A|B) / P(A)
              = co_count * N / (tag_a_freq * tag_b_freq)
    
    Lift > 1 说明正相关（A 出现时 B 也更可能出现）
    Lift = 1 说明独立
    Lift < 1 说明负相关
    """
    row = db.execute(
        "SELECT co_count, tag_a_freq, tag_b_freq FROM tag_cooccurrence"
        " WHERE tag_a=? AND tag_b=?",
        (min(tag_a, tag_b), max(tag_a, tag_b))).fetchone()
    if not row or not row["co_count"]:
        return None
    total = db.execute("SELECT COUNT(*) FROM question_tags").fetchone()[0]
    if not total:
        return None
    ca, fa, fb = row["co_count"], row["tag_a_freq"], row["tag_b_freq"]
    if not fa or not fb:
        return None
    p_ab = ca / total
    p_a = fa / total
    p_b = fb / total
    lift = p_ab / (p_a * p_b) if p_a and p_b else 0
    pmi = max(0, __import__("math").log2(p_ab / (p_a * p_b))) if p_ab and p_a and p_b else 0
    return {
        "tag_a": tag_a, "tag_b": tag_b,
        "co_count": ca, "tag_a_freq": fa, "tag_b_freq": fb,
        "total_questions": total,
        "lift": round(lift, 3),
        "pmi": round(pmi, 3),
    }


def top_cooccurring_tags(db, tag, limit=10, min_lift=0.0):
    """给定一个 tag，返回和它最常共现（Lift > min_lift）的其他 tags。
    
    用于：出卷时选 tag → 推荐搭配 tag；薄弱点诊断时给相关知识点。
    """
    rows = db.execute("""
        SELECT tag_a, tag_b, co_count, tag_a_freq, tag_b_freq
        FROM tag_cooccurrence
        WHERE tag_a=? OR tag_b=?
        ORDER BY co_count DESC
        LIMIT ?
    """, (tag, tag, limit * 3)).fetchall()  # 先多拉一点，过滤后够 limit
    
    results = []
    total = db.execute("SELECT COUNT(*) FROM question_tags").fetchone()[0] or 1
    for r in rows:
        other = r["tag_b"] if r["tag_a"] == tag else r["tag_a"]
        freq_self = r["tag_a_freq"] if r["tag_a"] == tag else r["tag_b_freq"]
        freq_other = r["tag_b_freq"] if r["tag_a"] == tag else r["tag_a_freq"]
        p_ab = r["co_count"] / total
        p_s = freq_self / total
        p_o = freq_other / total
        lift = p_ab / (p_s * p_o) if p_s and p_o else 0
        if lift >= min_lift:
            results.append({
                "tag": other, "co_count": r["co_count"],
                "other_freq": freq_other, "lift": round(lift, 3),
            })
        if len(results) >= limit:
            break
    return results


def all_tag_stats(db):
    """全量 tag 统计：频率、共现数、Lift 高的搭档。
    
    用于：出题时的 tag 覆盖规划 / 薄弱点大盘。
    """
    rows = db.execute("""
        SELECT qt.tag, COUNT(*) as freq
        FROM question_tags qt
        GROUP BY qt.tag
        ORDER BY freq DESC
    """).fetchall()
    
    tags = []
    for r in rows:
        tag = r["tag"]
        top_co = top_cooccurring_tags(db, tag, limit=5, min_lift=1.0)
        tags.append({
            "tag": tag, "freq": r["freq"],
            "top_cooccur": top_co,
        })
    return tags
