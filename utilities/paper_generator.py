# -*- coding: utf-8 -*-
"""英语智能出题：参考试卷素材整理与模型输出解析。

素材只保留题号、题干、答案、解析与标签等文本，不读取图片或 PDF；按字符预算截断，
避免一次提示词过大。考试链路与讲次链路各自独立，这里只做只读聚合，不改动任何业务数据。
"""
import json
import re

import config

_MAX_PAPER_TITLE = 120
_MAX_STEM = 520
_MAX_ANSWER = 260
_MAX_SOLUTION = 260
_MAX_TAGS = 120


def _short(value, limit):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


def _tags_text(value):
    if isinstance(value, str):
        return _short(value, _MAX_TAGS)
    if isinstance(value, (list, tuple)):
        return _short("、".join(str(item) for item in value if str(item).strip()), _MAX_TAGS)
    return ""


def _iter_parts(question):
    """展开母题与小问；有子题时只保留子题，避免重复占用篇幅。"""
    children = [item for item in (question.get("subquestions") or []) if isinstance(item, dict)]
    if children:
        for child in children:
            yield from _iter_parts(child)
    else:
        yield question


def _render_question(part):
    number = part.get("source_no") or part.get("no") or ""
    stem = _short(part.get("stem"), _MAX_STEM)
    lines = [f"[{number}] {stem}" if number else f"[?] {stem}"]
    answer = _short(part.get("answer"), _MAX_ANSWER)
    solution = _short(part.get("solution"), _MAX_SOLUTION)
    tags = _tags_text(part.get("tags"))
    if answer:
        lines.append(f"  答案：{answer}")
    if solution:
        lines.append(f"  解析：{solution}")
    if tags:
        lines.append(f"  标签：{tags}")
    return "\n".join(lines)


def _paper_heading(index, title, meta):
    return f"### 参考试卷 {index}：{_short(title, _MAX_PAPER_TITLE)}（{meta}）"


def _collect_system_bank(db, paper_ids, budget):
    if not paper_ids:
        return "", 0, 0
    marks = ",".join("?" for _ in paper_ids)
    papers = db.execute(
        "SELECT id,title,year,exam_type,description,full_score,question_count "
        f"FROM system_bank_papers WHERE id IN ({marks}) AND subject='英语'",
        tuple(paper_ids)).fetchall()
    if not papers:
        return "", 0, 0
    quota = max(1200, budget // max(1, len(papers)))
    chunks, used = [], 0
    question_count = 0
    for index, paper in enumerate(papers, 1):
        meta = "｜".join(str(value) for value in (
            "系统题库", paper["year"], paper["exam_type"],
            f"满分{paper['full_score']:g}" if paper["full_score"] is not None else "") if value)
        section = [_paper_heading(index, paper["title"], meta)]
        if paper["description"]:
            section.append(_short(paper["description"], 300))
        rows = db.execute(
            "SELECT question_json FROM system_bank_questions "
            "WHERE paper_id=? ORDER BY ordinal", (paper["id"],)).fetchall()
        local_used = 0
        for row in rows:
            try:
                question = json.loads(row["question_json"] or "{}")
            except (TypeError, ValueError):
                continue
            rendered = "\n".join(_render_question(part) for part in _iter_parts(question))
            if not rendered.strip():
                continue
            if local_used >= quota:
                section.append("……（本卷其余题目已省略）")
                break
            room = quota - local_used
            if len(rendered) > room:
                rendered = rendered[:room].rstrip() + "…"
            section.append(rendered)
            local_used += len(rendered)
            question_count += 1
        text = "\n\n".join(section)
        if used + len(text) > budget:
            text = text[:max(0, budget - used)].rstrip() + "…"
        chunks.append(text)
        used += len(text)
        if used >= budget:
            break
    return "\n\n".join(chunks), len(chunks), question_count


def _collect_course_exams(db, exam_ids, teacher_id, budget):
    if not exam_ids:
        return "", 0, 0
    marks = ",".join("?" for _ in exam_ids)
    sql = (
        "SELECT e.id,e.title,e.exam_date,e.full_score,e.scope_candidates,c.name AS course_name "
        "FROM exams e JOIN courses c ON c.id=e.course_id "
        "WHERE e.id IN (" + marks + ") AND COALESCE(c.workspace_owner_id,0)=0 AND c.subject='英语'")
    values = list(exam_ids)
    if not config.TEMPORARY_GLOBAL_TEACHER_ACCESS:
        sql += (" AND EXISTS(SELECT 1 FROM course_teachers ct "
                "WHERE ct.course_id=c.id AND ct.teacher_id=?)")
        values.append(teacher_id)
    rows = db.execute(sql, tuple(values)).fetchall()
    if not rows:
        return "", 0, 0
    quota = max(1200, budget // max(1, len(rows)))
    chunks, used, question_count = [], 0, 0
    for index, exam in enumerate(rows, 1):
        try:
            scope = json.loads(exam["scope_candidates"] or "[]")
        except (TypeError, ValueError):
            scope = []
        if not isinstance(scope, list) or not scope:
            continue
        meta = "｜".join(str(value) for value in (
            "课程考试", exam["course_name"], exam["exam_date"],
            f"满分{exam['full_score']:g}" if exam["full_score"] is not None else "") if value)
        section = [_paper_heading(index, exam["title"], meta)]
        local_used = 0
        for candidate in scope:
            if not isinstance(candidate, dict):
                continue
            rendered = "\n".join(_render_question(part) for part in _iter_parts(candidate))
            if not rendered.strip():
                continue
            if local_used >= quota:
                section.append("……（本卷其余题目已省略）")
                break
            room = quota - local_used
            if len(rendered) > room:
                rendered = rendered[:room].rstrip() + "…"
            section.append(rendered)
            local_used += len(rendered)
            question_count += 1
        text = "\n\n".join(section)
        if used + len(text) > budget:
            text = text[:max(0, budget - used)].rstrip() + "…"
        chunks.append(text)
        used += len(text)
        if used >= budget:
            break
    return "\n\n".join(chunks), len(chunks), question_count


def collect_reference_material(db, *, system_paper_ids, exam_ids, teacher_id, max_chars=36000):
    """汇总勾选的系统题库试卷与课程考试试卷，返回 (文本, 统计)。"""
    budget = max(4000, int(max_chars))
    system_text, system_count, system_questions = _collect_system_bank(
        db, system_paper_ids, int(budget * 0.55))
    exam_text, exam_count, exam_questions = _collect_course_exams(
        db, exam_ids, teacher_id, int(budget * 0.45))
    parts = [part for part in (system_text, exam_text) if part.strip()]
    stats = {
        "system_papers": system_count,
        "course_exams": exam_count,
        "questions": system_questions + exam_questions,
    }
    return "\n\n".join(parts), stats


def format_article_hints(articles):
    if not articles:
        return ""
    lines = []
    for index, item in enumerate(articles, 1):
        title = _short(item.get("title"), 160)
        url = _short(item.get("url"), 220)
        snippet = _short(item.get("snippet"), 300)
        line = f"{index}. {title}"
        if url:
            line += f"（{url}）"
        if snippet:
            line += f"\n   摘要：{snippet}"
        lines.append(line)
    return "\n".join(lines)


def strip_fence(text):
    value = str(text or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    return value.strip()


def extract_json(text):
    """尽量从模型回复中提取第一个完整 JSON 对象，失败返回 None。"""
    value = strip_fence(text)
    decoder = json.JSONDecoder()
    for index, char in enumerate(value):
        if char != "{":
            continue
        try:
            data, _ = decoder.raw_decode(value[index:])
        except (TypeError, ValueError):
            continue
        return data if isinstance(data, dict) else None
    return None


def extract_json_list(text):
    """从模型回复中提取 JSON 数组；输出被截断时保留已完整的题目对象。"""
    value = strip_fence(text)
    decoder = json.JSONDecoder()
    for index, char in enumerate(value):
        if char != "[":
            continue
        try:
            data, _ = decoder.raw_decode(value[index:])
        except (TypeError, ValueError):
            continue
        # 题干/标签里也会出现 [ ，只接受非空且元素全为对象的数组
        if isinstance(data, list) and data and all(isinstance(i, dict) for i in data):
            return data
    # 输出因 max_tokens 截断时数组不闭合，逐个解析开头处完整的对象。
    for index, char in enumerate(value):
        if char == "[":
            items = _salvage_json_objects(value[index:])
            if items:
                return items
    return None


def _salvage_json_objects(value):
    start = value.find("[")
    if start < 0:
        return None
    decoder = json.JSONDecoder()
    items, index, length = [], start + 1, len(value)
    while index < length:
        while index < length and value[index] in " \t\r\n,":
            index += 1
        if index >= length or value[index] != "{":
            break
        try:
            data, end = decoder.raw_decode(value[index:])
        except (TypeError, ValueError):
            break  # 第一个不完整的对象之后的内容全部丢弃
        if isinstance(data, dict):
            items.append(data)
        index += end
    return items or None


def clear_question_keys(items):
    """多段结果合并后重新编号，避免各段重复使用 q1 造成 key 冲突。"""
    for item in items or []:
        if not isinstance(item, dict):
            continue
        item.pop("key", None)
        children = item.get("subquestions")
        if isinstance(children, list):
            clear_question_keys(children)


_SUMMARY_SECTION_RE = re.compile(r"(命题覆盖|答案速查|双向细目|评分标准汇总)")


def _split_long_section(section, max_chars):
    pieces, buf, size = [], [], 0
    for line in section.splitlines(keepends=True):
        if buf and size + len(line) > max_chars:
            pieces.append("".join(buf))
            buf, size = [], 0
        buf.append(line)
        size += len(line)
    if buf:
        pieces.append("".join(buf))
    return pieces


def structure_chunks(markdown, max_chars=7000):
    """按标题把试卷切成若干段，逐段结构化，避免单次输出超出模型上限。"""
    text = str(markdown or "").strip()
    if not text:
        return []
    segments = re.split(r"(?m)^(?=#{1,3}\s)", text)
    body = [seg for seg in segments
            if seg.strip() and not _SUMMARY_SECTION_RE.search(seg.split("\n", 1)[0])]
    if not body:
        body = [seg for seg in segments if seg.strip()]
    if not body:
        return [text]
    chunks, buf, size = [], [], 0
    for segment in body:
        parts = _split_long_section(segment, max_chars) if len(segment) > max_chars else [segment]
        for part in parts:
            if buf and size + len(part) > max_chars:
                chunks.append("\n\n".join(buf))
                buf, size = [], 0
            buf.append(part)
            size += len(part)
    if buf:
        chunks.append("\n\n".join(buf))
    return chunks


def _clean_tags(value):
    if isinstance(value, str):
        value = re.split(r"[,，、;；\s]+", value)
    if not isinstance(value, (list, tuple)):
        return []
    tags = []
    for item in value:
        text = re.sub(r"\s+", " ", str(item or "")).strip()
        if text and text not in tags:
            tags.append(text[:30])
    return tags[:8]


def _question_score(value):
    try:
        score = float(value)
    except (TypeError, ValueError):
        return 0.0
    if score < 0 or score > 100:
        return 0.0
    return round(score, 2)


def _normalize_question(item, index, key):
    if not isinstance(item, dict):
        return None
    stem = str(item.get("stem") or "").strip()
    if not stem:
        return None
    subquestions = []
    children = item.get("subquestions")
    if isinstance(children, list):
        for child_index, child in enumerate(children[:60], 1):
            cleaned = _normalize_question(child, child_index, f"{key}-{child_index}")
            if cleaned:
                subquestions.append(cleaned)
    return {
        "key": str(item.get("key") or key).strip()[:60] or key,
        "no": str(item.get("no") or index).strip()[:30],
        "stem": stem[:8000],
        "answer": str(item.get("answer") or "").strip()[:4000],
        "solution": str(item.get("solution") or "").strip()[:4000],
        "tags": _clean_tags(item.get("tags")),
        "full_score": _question_score(item.get("full_score")),
        "subquestions": subquestions,
    }


def normalize_questions(raw):
    """把模型输出的题目数组整理成草稿包 scope_candidates 结构。"""
    if not isinstance(raw, list):
        return []
    questions = []
    for index, item in enumerate(raw[:150], 1):
        cleaned = _normalize_question(item, index, f"q{index}")
        if cleaned:
            questions.append(cleaned)
    return questions


def total_score(questions):
    total = 0.0
    for question in questions or []:
        children = question.get("subquestions") or []
        if children:
            total += sum(_question_score(child.get("full_score")) for child in children)
        else:
            total += _question_score(question.get("full_score"))
    return round(total, 2)


def reading_directions(blueprint):
    if not isinstance(blueprint, dict):
        return []
    directions = blueprint.get("reading_directions")
    if not isinstance(directions, list):
        return []
    cleaned = []
    for item in directions:
        if isinstance(item, dict):
            keywords = item.get("keywords") or []
            if isinstance(keywords, str):
                keywords = [keywords]
            keywords = [str(word).strip() for word in keywords if str(word).strip()]
            theme = str(item.get("theme") or "").strip()
            if keywords or theme:
                cleaned.append({"theme": theme, "keywords": keywords or [theme]})
        elif isinstance(item, str) and item.strip():
            cleaned.append({"theme": item.strip(), "keywords": [item.strip()]})
    return cleaned[:3]


def plan_sections(blueprint):
    """把蓝图的 paper_structure 规整为可分并发生成的分节计划。"""
    if not isinstance(blueprint, dict):
        return []
    raw = blueprint.get("paper_structure")
    if not isinstance(raw, list):
        return []
    sections = []
    for index, item in enumerate(raw, 1):
        if isinstance(item, str):
            name = item.strip()
            question_types, items, score, notes = [], 0, 0.0, ""
        elif isinstance(item, dict):
            name = str(item.get("section") or "").strip()
            types = item.get("question_types") or []
            if isinstance(types, str):
                types = [types]
            question_types = [str(value).strip() for value in types if str(value).strip()]
            try:
                items = int(item.get("items") or 0)
            except (TypeError, ValueError):
                items = 0
            try:
                score = float(item.get("score") or 0)
            except (TypeError, ValueError):
                score = 0.0
            notes = str(item.get("notes") or "").strip()
        else:
            continue
        if not name and not question_types:
            continue
        sections.append({
            "index": index,
            "section": name or f"第{index}大题",
            "question_types": question_types,
            "items": max(0, items),
            "score": round(max(0.0, score), 2),
            "notes": notes[:300],
        })
    return sections[:15]


def section_start_numbers(sections):
    """按蓝图题量推算每一节的全局起始题号。"""
    start = 1
    starts = []
    for section in sections or []:
        starts.append(start)
        start += section.get("items") or 0
    return starts


def section_token_budget(items, base_tokens):
    """按题量估算单节初始 max_tokens，重试时再逐次翻倍。"""
    try:
        base = int(base_tokens)
    except (TypeError, ValueError):
        base = 32768
    base = max(8192, base)
    if not items or items <= 0:
        return base
    estimate = 4096 + int(items) * 900
    return max(8192, min(base, estimate))


def reference_slice(reference, section, limit=9000):
    """从参考材料中截取与该题型最相关的一段，找不到时回落到开头。"""
    value = str(reference or "")
    if len(value) <= limit:
        return value
    keywords = [section.get("section") or ""] + list(section.get("question_types") or [])
    for keyword in keywords:
        keyword = str(keyword).strip()
        if not keyword:
            continue
        position = value.find(keyword)
        if position < 0:
            continue
        start = max(0, position - 1200)
        return value[start:start + limit]
    return value[:limit]


def compose_paper(*, title, grade, blueprint, sections, section_texts):
    """把各节 Markdown 按蓝图顺序拼成整卷，并补统一标题与考试说明。"""
    try:
        total = float((blueprint or {}).get("total_score") or 0)
    except (TypeError, ValueError):
        total = 0.0
    try:
        minutes = int((blueprint or {}).get("time_limit_minutes") or 0)
    except (TypeError, ValueError):
        minutes = 0
    head = [f"# {title}", "", f"## {grade}英语试卷", ""]
    meta = []
    if total:
        meta.append(f"满分：{total:g}分")
    if minutes:
        meta.append(f"考试时间：{minutes}分钟")
    if meta:
        head.append("　".join(meta))
        head.append("")
    count = len([text for text in (section_texts or []) if text.strip()])
    notes = ["**注意事项：**", ""]
    if count:
        notes.append(f"1. 本卷共 {count} 大题，请按题目要求作答。")
    notes.append("2. 请将答案填写在答题纸上，在试卷上作答一律不得分。")
    notes.append("3. 考试结束后，请将试卷和答题纸一并交回。")
    body = ["\n".join(head).strip(), "\n".join(notes).strip()]
    for text in section_texts or []:
        if text and text.strip():
            body.append(text.strip())
    return "\n\n".join(body).strip() + "\n"
